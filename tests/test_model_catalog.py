"""内置 vendor 模型目录与 Model Bind 归属 vendor 语义测试.

覆盖 :mod:`coding.proxy.vendors.model_catalog` 的合成/identity 规则、
vendor ``supports_model`` 判定矩阵、executor 链头（归属 vendor）+ 尾部
（订阅顺序）链路与同档模型换算、ModelMapper identity 命中优先级。
"""

from __future__ import annotations

import pytest

from coding.proxy.config.routing import ModelMappingRule, ModelPricingEntry
from coding.proxy.config.session_policy import BindableModel
from coding.proxy.config.vendors import AnthropicConfig, ZhipuConfig
from coding.proxy.routing.model_mapper import ModelMapper
from coding.proxy.vendors.anthropic import AnthropicVendor
from coding.proxy.vendors.base import FailoverConfig
from coding.proxy.vendors.model_catalog import (
    BUILTIN_CATALOG,
    builtin_entries_for,
    builtin_identity_rules,
    compose_bindable_catalog,
    model_version,
    offline_key,
)
from coding.proxy.vendors.zhipu import ZhipuVendor

# ── compose_bindable_catalog ────────────────────────────────


def _cfg(label: str, model: str, tiers: list[str] | None = None, **kw) -> BindableModel:
    return BindableModel(label=label, model=model, tiers=tiers or [], **kw)


class TestComposeCatalog:
    def test_empty_config_means_no_customization(self):
        """config 清单为空 = 不做定制：内置目录 ∪ pricing 照常进下拉（不再「空即关闭」）."""
        cat = compose_bindable_catalog(["zhipu", "anthropic"], [])
        models = {e["model"] for e in cat}
        assert "glm-5.4" in models and "claude-opus-4-8" in models
        assert all(e["vendor"] != "custom" for e in cat)

    def test_builtin_filtered_by_active_vendors(self):
        cat = compose_bindable_catalog(["zhipu"], [_cfg("A", "glm-5.3")])
        models = {e["model"] for e in cat}
        assert "glm-5.3" in models
        assert all(not m.startswith("claude-") for m in models)

    def test_config_entry_overrides_label_and_tiers(self):
        cat = compose_bindable_catalog(
            ["zhipu"], [_cfg("我的 GLM", "glm-5.3", ["zhipu"])]
        )
        glm = next(e for e in cat if e["model"] == "glm-5.3")
        assert glm["label"] == "我的 GLM"
        assert glm["tiers"] == ["zhipu"]

    def test_config_override_empty_tiers_inherits_builtin_lock(self):
        """config 同名条目 tiers 留空 → 继承内置目录的归属 tiers."""
        cat = compose_bindable_catalog(["zhipu"], [_cfg("GLM", "glm-5.3")])
        glm = next(e for e in cat if e["model"] == "glm-5.3")
        assert glm["tiers"] == ["zhipu"]

    def test_exclude_removes_builtin_entry(self):
        cat = compose_bindable_catalog(
            ["zhipu"], [_cfg("X", "glm-4.5-air", exclude=True)]
        )
        assert all(e["model"] != "glm-4.5-air" for e in cat)

    def test_builtin_kept_via_relay_vendor_when_owner_leaves_chain(self):
        """anthropic 出链但 copilot 仍在链：claude-* 仍可绑（热切换不丢已绑模型覆盖）."""
        cat = compose_bindable_catalog(["zhipu", "copilot"], [])
        models = {e["model"] for e in cat}
        assert "claude-opus-4-8" in models
        opus = next(e for e in cat if e["model"] == "claude-opus-4-8")
        assert opus["vendor"] == "anthropic"
        # anthropic 与中继 vendor 都出链 → 不再进目录
        cat2 = compose_bindable_catalog(["zhipu"], [])
        assert all(not e["model"].startswith("claude-") for e in cat2)
        # 中继保留的条目同样可被 exclude 剔除（不算「非内置」而告警失效）
        cat3 = compose_bindable_catalog(
            ["zhipu", "copilot"], [_cfg("X", "claude-opus-4-8", exclude=True)]
        )
        assert all(e["model"] != "claude-opus-4-8" for e in cat3)

    def test_custom_entry_kept_with_vendor_custom(self):
        cat = compose_bindable_catalog(["zhipu"], [_cfg("Opus", "claude-opus-4.6")])
        custom = next(e for e in cat if e["model"] == "claude-opus-4.6")
        assert custom["vendor"] == "custom"
        assert custom["tiers"] == []

    def test_same_model_deduped_between_builtin_and_config(self):
        cat = compose_bindable_catalog(["zhipu"], [_cfg("GLM 5.3", "glm-5.3")])
        assert [e["model"] for e in cat].count("glm-5.3") == 1

    def test_label_collision_falls_back_to_model_name(self):
        # config 用内置 label 指向不同 model → 内置同名 label 条目降级
        cat = compose_bindable_catalog(
            ["zhipu"],
            [_cfg("GLM 5.3", "glm-my-custom")],
        )
        labels = [e["label"] for e in cat]
        # 内置 GLM 5.3 label 已被自定义条目占用，glm-5.3 条目降级用 model 名
        assert labels.count("GLM 5.3") == 1
        assert "glm-5.3" in labels

    def test_exclude_on_non_builtin_model_is_noop(self):
        cat = compose_bindable_catalog(
            ["zhipu"], [_cfg("X", "not-a-builtin", exclude=True)]
        )
        assert any(e["model"] == "not-a-builtin" for e in cat)

    def test_builtin_catalog_labels_and_models_unique(self):
        for vendor, entries in BUILTIN_CATALOG.items():
            labels = [e.label for e in entries]
            models = [e.model for e in entries]
            assert len(labels) == len(set(labels)), vendor
            assert len(models) == len(set(models)), vendor

    def test_builtin_entries_pin_owner_vendor(self):
        for entry in builtin_entries_for("zhipu") + builtin_entries_for("anthropic"):
            assert entry.tiers == (entry.vendor,)

    def test_zhipu_glm_5_4_in_builtin_catalog(self):
        """回归：pricing 与调用记录不是目录来源，GLM 5.4 须随内置目录进下拉."""
        cat = compose_bindable_catalog(["zhipu"], [_cfg("A", "glm-5.3")])
        glm = next(e for e in cat if e["model"] == "glm-5.4")
        assert (glm["label"], glm["vendor"], glm["tiers"]) == (
            "GLM 5.4",
            "zhipu",
            ["zhipu"],
        )


def _price(vendor: str, model: str, online: bool = True) -> ModelPricingEntry:
    return ModelPricingEntry(vendor=vendor, model=model, online=online)


class TestPricingDerivedCatalog:
    """pricing 行并入目录：native vendor 配价即入下拉，online=false 只下线不删除."""

    def test_native_vendor_priced_model_derives_entry(self):
        cat = compose_bindable_catalog(
            ["zhipu"], [_cfg("A", "glm-5.3")], [_price("zhipu", "glm-5.5")]
        )
        derived = next(e for e in cat if e["model"] == "glm-5.5")
        assert (derived["label"], derived["vendor"], derived["tiers"]) == (
            "glm-5.5",
            "zhipu",
            ["zhipu"],
        )
        assert "offline" not in derived

    def test_anthropic_priced_claude_derives_entry(self):
        """anthropic 行配价即入目录：haiku-5-5 等新型号无需改内置目录或 bindable_models."""
        cat = compose_bindable_catalog(
            ["zhipu", "anthropic"], [], [_price("anthropic", "claude-haiku-5-5")]
        )
        derived = next(e for e in cat if e["model"] == "claude-haiku-5-5")
        assert (derived["label"], derived["vendor"], derived["tiers"]) == (
            "claude-haiku-5-5",
            "anthropic",
            ["anthropic"],
        )

    def test_non_native_prefix_pricing_not_derived(self):
        """非本 vendor 原生前缀族、无前缀族 vendor 与未激活 vendor 的行不派生."""
        cat = compose_bindable_catalog(
            ["zhipu", "anthropic"],
            [_cfg("A", "glm-5.3")],
            [
                _price("anthropic", "glm-x-9"),
                _price("gemini", "gemini-x-9"),
                _price("copilot", "claude-haiku-4.5"),
                _price("kimi", "kimi-k3"),
            ],
        )
        models = {e["model"] for e in cat}
        assert not {"glm-x-9", "gemini-x-9", "claude-haiku-4.5", "kimi-k3"} & models

    def test_inactive_vendor_pricing_not_derived(self):
        cat = compose_bindable_catalog(
            ["zhipu"], [_cfg("A", "glm-5.3")], [_price("kimi", "kimi-k3")]
        )
        assert all(e["model"] != "kimi-k3" for e in cat)

    def test_pricing_label_used_on_derived_entry(self):
        row = ModelPricingEntry(
            vendor="anthropic", model="claude-haiku-5-5", label="Haiku 5.5"
        )
        cat = compose_bindable_catalog(["anthropic"], [], [row])
        derived = next(e for e in cat if e["model"] == "claude-haiku-5-5")
        assert derived["label"] == "Haiku 5.5"

    def test_pricing_label_overrides_builtin_label(self):
        """pricing label 覆盖内置 label；日期快照别名行的 label 经 offline_key 归一后同样生效."""
        cat = compose_bindable_catalog(
            ["anthropic"],
            [],
            [
                ModelPricingEntry(
                    vendor="anthropic",
                    model="claude-haiku-4-5-20251001",
                    label="Haiku 4.5",
                )
            ],
        )
        builtin = next(e for e in cat if e["model"] == "claude-haiku-4-5")
        assert builtin["label"] == "Haiku 4.5"

    def test_pricing_label_priority_below_config(self):
        cat = compose_bindable_catalog(
            ["anthropic"],
            [_cfg("我的 Haiku", "claude-haiku-5-5")],
            [
                ModelPricingEntry(
                    vendor="anthropic", model="claude-haiku-5-5", label="Haiku 5.5"
                )
            ],
        )
        derived = next(e for e in cat if e["model"] == "claude-haiku-5-5")
        assert derived["label"] == "我的 Haiku"

    def test_empty_pricing_label_falls_back(self):
        cat = compose_bindable_catalog(
            ["anthropic"],
            [],
            [ModelPricingEntry(vendor="anthropic", model="claude-opus-5-5", label="")],
        )
        builtin = next(e for e in cat if e["model"] == "claude-opus-5-5")
        assert builtin["label"] == "Opus 5.5"

    def test_priced_builtin_model_deduped_builtin_label_wins(self):
        cat = compose_bindable_catalog(
            ["zhipu"], [_cfg("A", "claude-opus-4.6")], [_price("zhipu", "glm-5.3")]
        )
        assert [e["model"] for e in cat].count("glm-5.3") == 1
        builtin = next(e for e in cat if e["model"] == "glm-5.3")
        assert builtin["label"] == "GLM 5.3"

    def test_config_entry_overrides_pricing_derived(self):
        cat = compose_bindable_catalog(
            ["zhipu"],
            [_cfg("我的 GLM", "glm-5.5", ["zhipu"])],
            [_price("zhipu", "glm-5.5")],
        )
        derived = next(e for e in cat if e["model"] == "glm-5.5")
        assert derived["label"] == "我的 GLM"
        assert derived["tiers"] == ["zhipu"]

    def test_offline_row_marks_derived_entry(self):
        cat = compose_bindable_catalog(
            ["zhipu"],
            [_cfg("A", "glm-5.3")],
            [_price("zhipu", "glm-5.5", online=False)],
        )
        derived = next(e for e in cat if e["model"] == "glm-5.5")
        assert derived["offline"] is True

    def test_offline_row_marks_builtin_entry(self):
        cat = compose_bindable_catalog(
            ["zhipu"],
            [_cfg("A", "glm-5.3")],
            [_price("zhipu", "glm-5.3", online=False)],
        )
        builtin = next(e for e in cat if e["model"] == "glm-5.3")
        assert builtin["offline"] is True

    def test_any_row_offline_marks_model(self):
        """下线以 model 为粒度：同名任一 pricing 行 online=false 即下线."""
        cat = compose_bindable_catalog(
            ["zhipu"],
            [_cfg("A", "glm-5.3")],
            [_price("zhipu", "glm-5.5"), _price("minimax", "glm-5.5", online=False)],
        )
        assert next(e for e in cat if e["model"] == "glm-5.5")["offline"] is True

    @pytest.mark.parametrize(
        "row_model",
        [
            "claude-haiku-4-5-20251001",  # anthropic 日期快照名
            "claude-haiku-4.5",  # copilot 点号写法
            "Claude-Haiku-4-5",  # 大小写
        ],
    )
    def test_offline_row_matches_builtin_by_alias(self, row_model):
        """pricing 行用上游实际模型名、目录用族名：按归一键互配，下线对别名行同样生效."""
        cat = compose_bindable_catalog(
            ["anthropic"], [], [_price("anthropic", row_model, online=False)]
        )
        entry = next(e for e in cat if e["model"] == "claude-haiku-4-5")
        assert entry["offline"] is True
        # 相邻型号不受牵连
        assert "offline" not in next(
            e for e in cat if e["model"] == "claude-sonnet-4-6"
        )

    def test_offline_key_rules(self):
        assert offline_key("claude-haiku-4.5") == offline_key("claude-haiku-4-5")
        assert offline_key("claude-opus-4-7-20260101") == "claude-opus-4-7"
        # 版本号中的数字不是日期后缀
        assert offline_key("glm-5.3-flash") == "glm-5-3-flash"

    def test_empty_config_still_derives_from_pricing(self):
        """bindable_models 空清单时 pricing 派生条目照常进下拉."""
        cat = compose_bindable_catalog(["zhipu"], [], [_price("zhipu", "glm-5.5")])
        assert any(e["model"] == "glm-5.5" and e["vendor"] == "zhipu" for e in cat)

    def test_catalog_grouped_by_active_vendor_then_version(self):
        """下拉顺序 = 按激活链 vendor 位次分组（订阅状态顺序），组内版本降序."""
        cat = compose_bindable_catalog(
            ["anthropic", "zhipu", "minimax"],
            [_cfg("自定义", "my-model", ["zhipu"]), _cfg("无归属", "orphan")],
            [_price("anthropic", "claude-haiku-5-5")],
        )
        models = [e["model"] for e in cat]
        # anthropic 组：同版本 (5,5) 内置条目先于 pricing 派生条目
        assert models[:3] == [
            "claude-sonnet-5-5",
            "claude-opus-5-5",
            "claude-haiku-5-5",
        ]
        assert models.index("claude-haiku-4-5") < models.index("glm-5.4")
        assert models.index("glm-4.7") < models.index("minimax-m2.7")
        # 无归属 custom 排最后；归属 vendor 在链上的 custom 按归属分组
        assert models[-1] == "orphan"
        assert models.index("my-model") < models.index("minimax-m2.7")

    def test_catalog_group_order_follows_active_vendor_order(self):
        cat = compose_bindable_catalog(["zhipu", "anthropic"], [])
        assert cat[0]["vendor"] == "zhipu"
        assert {e["vendor"] for e in cat if e["model"].startswith("glm-")} == {"zhipu"}

    def test_relay_entry_ranks_after_active_chain(self):
        """anthropic 出链、copilot 中继承接的 claude-* 条目排在链上 vendor 组之后."""
        cat = compose_bindable_catalog(["zhipu", "copilot"], [])
        models = [e["model"] for e in cat]
        assert models[-1].startswith("claude-")
        assert all(m.startswith("glm-") for m in models[:10])

    def test_offline_derived_model_keeps_identity_rule(self):
        """下线模型保留 identity 规则：已绑会话继续 exact 命中原名，不被回退改写."""
        cat = compose_bindable_catalog(
            ["zhipu"],
            [_cfg("A", "glm-5.3")],
            [_price("zhipu", "glm-5.5", online=False)],
        )
        rules = builtin_identity_rules(cat)
        assert any(r.pattern == "glm-5.5" and r.vendors == ["zhipu"] for r in rules)


def test_model_version_parses_major_minor():
    assert model_version("glm-5.3-flash") == (5, 3)
    assert model_version("claude-opus-4-8") == (4, 8)
    assert model_version("claude-sonnet-5-5") == (5, 5)
    assert model_version("minimax-m2.7") == (2, 7)
    assert model_version("qwen3.6-plus") == (3, 6)
    assert model_version("no-version-here") is None


# ── builtin_identity_rules ──────────────────────────────────


class TestIdentityRules:
    def test_native_vendor_models_get_identity_rules(self):
        cat = compose_bindable_catalog(["zhipu", "anthropic"], [_cfg("A", "glm-5.3")])
        rules = builtin_identity_rules(cat)
        zhipu_rules = {r.pattern for r in rules if r.vendors == ["zhipu"]}
        assert "glm-5.3" in zhipu_rules
        assert all(r.pattern == r.target and not r.is_regex for r in rules)

    def test_glm_5_4_gets_identity_rule(self):
        """内置目录里的 GLM 5.4 发往 zhipu 时 exact 命中原名，不被 default 回退改写."""
        cat = compose_bindable_catalog(["zhipu"], [_cfg("A", "glm-5.3")])
        rules = builtin_identity_rules(cat)
        assert any(r.pattern == "glm-5.4" and r.vendors == ["zhipu"] for r in rules)

    def test_anthropic_entries_get_no_rules(self):
        """anthropic 恒等透传，不进 ModelMapper 规则空间."""
        cat = compose_bindable_catalog(["anthropic"], [_cfg("A", "claude-opus-4-6")])
        assert builtin_identity_rules(cat) == []

    def test_custom_entry_tiers_get_rule(self):
        cat = compose_bindable_catalog(["zhipu"], [_cfg("M", "glm-9.9", ["zhipu"])])
        rules = builtin_identity_rules(cat)
        assert any(r.pattern == "glm-9.9" and r.vendors == ["zhipu"] for r in rules)

    def test_custom_entry_empty_tiers_prefix_fallback(self):
        """custom 条目 tiers 为空时按前缀族兜底归属."""
        cat = compose_bindable_catalog(["zhipu"], [_cfg("M", "glm-9.9")])
        rules = builtin_identity_rules(cat)
        assert any(r.pattern == "glm-9.9" and r.vendors == ["zhipu"] for r in rules)

    def test_user_explicit_rule_wins_over_identity(self):
        """ModelMapper exact 优先级：用户显式规则先命中."""
        user = [
            ModelMappingRule(pattern="glm-5.3", target="glm-5.1", vendors=["zhipu"])
        ]
        identity = [
            ModelMappingRule(
                pattern="glm-5.3", target="glm-5.3", is_regex=False, vendors=["zhipu"]
            )
        ]
        mapper = ModelMapper([*user, *identity])
        assert mapper.map_with_reason("glm-5.3", vendor="zhipu") == (
            "glm-5.1",
            "exact",
        )


# ── supports_model 判定矩阵 ─────────────────────────────────


def _zhipu_vendor() -> ZhipuVendor:
    mapper = ModelMapper(
        [
            *builtin_identity_rules(
                compose_bindable_catalog(["zhipu"], [_cfg("A", "glm-5.3")])
            ),
            ModelMappingRule(
                pattern="claude-sonnet-.*",
                target="glm-5.1",
                is_regex=True,
                vendors=["zhipu"],
            ),
        ]
    )
    return ZhipuVendor(ZhipuConfig(api_key="k"), mapper)


def _anthropic_vendor() -> AnthropicVendor:
    return AnthropicVendor(AnthropicConfig(), FailoverConfig())


class TestSupportsModel:
    def test_anthropic_supports_own_family(self):
        v = _anthropic_vendor()
        assert v.supports_model("claude-opus-4-6") is True

    def test_anthropic_rejects_foreign_native(self):
        v = _anthropic_vendor()
        assert v.supports_model("glm-5.3") is False
        assert v.supports_model("qwen3.6-plus") is False

    def test_anthropic_unknown_model_passthrough(self):
        v = _anthropic_vendor()
        assert v.supports_model("my-private-finetune") is True

    def test_zhipu_supports_catalog_model_via_identity(self):
        assert _zhipu_vendor().supports_model("glm-5.3") is True

    def test_zhipu_supports_mapped_claude_via_pattern(self):
        assert _zhipu_vendor().supports_model("claude-sonnet-4-6") is True

    def test_native_rejects_foreign_native(self):
        """zhipu 对他族原生名（如 minimax）不支持（无 exact/pattern 命中）."""
        v = _zhipu_vendor()
        assert v.supports_model("minimax-m2.7") is False


# ── executor 链头 + 尾部链路与模型换算 ──────────────────────


@pytest.mark.asyncio
async def test_unsupported_bound_model_skips_only_via_plan_not_gate():
    """模型门控已移出 _try_gate_tier：gate 恒放行，不认识绑定模型的 tier 由计划产出 None 跳过."""
    import inspect
    from unittest.mock import AsyncMock, MagicMock

    from coding.proxy.vendors.base import VendorResponse
    from tests.test_router_executor import _executor, _make_tier, _mock_vendor

    # gate 不再接受 bound_model（防止模型门控被悄悄加回、与计划各管一半）
    assert "bound_model" not in inspect.signature(_executor()._try_gate_tier).parameters

    # 端到端：无归属自定义模型，不认识它的 tier 不收到请求，认识的 tier 接单
    zhipu = _mock_vendor(name="zhipu")
    zhipu.supports_model = MagicMock(return_value=False)
    anthropic = _mock_vendor(name="anthropic")
    anthropic.supports_model = MagicMock(return_value=True)
    anthropic.send_message = AsyncMock(
        return_value=VendorResponse(status_code=200, raw_body=b"{}")
    )
    from coding.proxy.routing.session_policy import SessionPolicyResolver

    resolver = SessionPolicyResolver()
    resolver.upsert("s", [], model="my-ft")
    router = MagicMock()
    router.get_known_models.return_value = [
        {"label": "FT", "model": "my-ft", "tiers": [], "vendor": "custom"}
    ]
    ex = _executor(
        [_make_tier(zhipu), _make_tier(anthropic)],
        router=router,
        session_policy_resolver=resolver,
    )
    resp = await ex.execute_message(
        {"model": "claude-opus-4-8", "metadata": {"user_id": "s"}}, {}
    )
    assert resp.status_code == 200
    zhipu.send_message.assert_not_called()
    assert anthropic.send_message.call_args[0][0]["model"] == "my-ft"


def test_plan_bound_models_head_gates_tail_converts():
    """链头按 supports_model 门控（认识发原名、不认识跳过）；回退 tier 按档位换算."""
    from unittest.mock import MagicMock

    from tests.test_router_executor import _executor, _make_tier, _mock_vendor

    zhipu = _mock_vendor(name="zhipu")
    zhipu.supports_model = MagicMock(return_value=True)
    zhipu.map_model_with_reason = MagicMock(
        side_effect=lambda m: (
            ("glm-5.4", "exact") if m == "claude-opus-4-8" else ("glm-5.1", "default")
        )
    )
    anthropic = _mock_vendor(name="anthropic")
    anthropic.supports_model = MagicMock(side_effect=lambda m: m.startswith("claude-"))
    anthropic.map_model_with_reason = MagicMock(side_effect=lambda m: (m, "vendor"))
    tiers = [_make_tier(zhipu), _make_tier(anthropic)]
    exec_inst = _executor(tiers)

    plan = exec_inst._plan_bound_models(
        "glm-5.4", "claude-sonnet-4-6", tiers, ["zhipu"]
    )
    assert plan == {"zhipu": "glm-5.4", "anthropic": "claude-opus-4-8"}
    assert exec_inst._plan_bound_models(None, "claude-sonnet-4-6", tiers) == {}

    # 链头不认识绑定模型 → 跳过（None），不换成别的模型作答
    zhipu.supports_model = MagicMock(return_value=False)
    plan = exec_inst._plan_bound_models("glm-5.4", "claude-opus-4-8", tiers, ["zhipu"])
    assert plan["zhipu"] is None

    # 无链头（无归属自定义条目）：认识的 tier 发原名，其余跳过
    zhipu.supports_model = MagicMock(return_value=False)
    anthropic.supports_model = MagicMock(return_value=True)
    plan = exec_inst._plan_bound_models("my-ft", "claude-opus-4-8", tiers, [])
    assert plan == {"zhipu": None, "anthropic": "my-ft"}


def test_pinned_model_head_then_subscription_tail():
    """绑定模型带归属 tiers 时：归属 vendor 置头，其余按订阅顺序垫尾（可回退）."""
    from unittest.mock import MagicMock

    from tests.test_router_executor import _executor, _make_tier, _mock_vendor

    zhipu_tier = _make_tier(_mock_vendor(name="zhipu"))
    anthropic_tier = _make_tier(_mock_vendor(name="anthropic"))
    router = MagicMock()
    router.get_known_models.return_value = [
        {"label": "GLM 5.3", "model": "glm-5.3", "tiers": ["zhipu"], "vendor": "zhipu"}
    ]
    exec_inst = _executor([zhipu_tier, anthropic_tier], router=router)
    from coding.proxy.config.session_policy import (
        SessionPolicy,
        SessionPolicyMatch,
    )

    policy = SessionPolicy(
        name="runtime:s",
        match=SessionPolicyMatch(session_keys=["s"]),
        tiers=["zhipu"],
        model="glm-5.3",
    )
    effective = exec_inst._resolve_effective_tiers("s", policy=policy)
    assert [t.name for t in effective] == ["zhipu", "anthropic"]


def test_unpinned_model_keeps_reorder_with_tail():
    """custom 条目（tiers 空）按用户点名 vendor「置头 + 垫尾」（链头无目录归属可取）."""
    from unittest.mock import MagicMock

    from coding.proxy.config.session_policy import (
        SessionPolicy,
        SessionPolicyMatch,
    )
    from tests.test_router_executor import _executor, _make_tier, _mock_vendor

    zhipu_tier = _make_tier(_mock_vendor(name="zhipu"))
    anthropic_tier = _make_tier(_mock_vendor(name="anthropic"))
    router = MagicMock()
    router.get_known_models.return_value = [
        {"label": "C", "model": "claude-opus-4.6", "tiers": [], "vendor": "custom"}
    ]
    exec_inst = _executor([zhipu_tier, anthropic_tier], router=router)
    policy = SessionPolicy(
        name="runtime:s",
        match=SessionPolicyMatch(session_keys=["s"]),
        tiers=["anthropic"],
        model="claude-opus-4.6",
    )
    effective = exec_inst._resolve_effective_tiers("s", policy=policy)
    assert [t.name for t in effective] == ["anthropic", "zhipu"]


def test_pinned_model_honors_explicit_vendor_order():
    """绑定模型 + 用户显式点名多 vendor：按用户顺序置头，其余垫尾."""
    from unittest.mock import MagicMock

    from coding.proxy.config.session_policy import (
        SessionPolicy,
        SessionPolicyMatch,
    )
    from tests.test_router_executor import _executor, _make_tier, _mock_vendor

    zhipu_tier = _make_tier(_mock_vendor(name="zhipu"))
    anthropic_tier = _make_tier(_mock_vendor(name="anthropic"))
    copilot_tier = _make_tier(_mock_vendor(name="copilot"))
    router = MagicMock()
    router.get_known_models.return_value = [
        {"label": "GLM 5.3", "model": "glm-5.3", "tiers": ["zhipu"], "vendor": "zhipu"}
    ]
    exec_inst = _executor([zhipu_tier, anthropic_tier, copilot_tier], router=router)
    policy = SessionPolicy(
        name="runtime:s",
        match=SessionPolicyMatch(session_keys=["s"]),
        tiers=["copilot", "zhipu"],
        model="glm-5.3",
    )
    effective = exec_inst._resolve_effective_tiers("s", policy=policy)
    assert [t.name for t in effective] == ["copilot", "zhipu", "anthropic"]


# ── 评审修复守护（对抗性 review 确认项） ─────────────────────


class TestReviewFixes:
    def test_identity_rule_skips_user_covered_model(self):
        """用户通配/正则规则已覆盖的模型不再合成 identity exact 规则（防遮蔽）."""
        catalog = compose_bindable_catalog(["zhipu"], [_cfg("A", "glm-5.3")])
        user = [
            ModelMappingRule(
                pattern="glm-5.*", target="glm-4.5", is_regex=True, vendors=["zhipu"]
            )
        ]
        rules = builtin_identity_rules(catalog, user)
        assert not any(r.pattern == "glm-5.3" for r in rules)
        # 用户规则保持生效
        mapper = ModelMapper([*user, *rules])
        assert mapper.map_with_reason("glm-5.3", vendor="zhipu") == (
            "glm-4.5",
            "pattern",
        )

    def test_identity_rule_synthesized_when_user_rule_absent(self):
        catalog = compose_bindable_catalog(["zhipu"], [_cfg("A", "glm-5.3")])
        rules = builtin_identity_rules(catalog, [])
        assert any(r.pattern == "glm-5.3" for r in rules)

    def test_exclude_entry_label_not_in_conflict_map(self):
        """exclude 剔除的条目本身不进目录，其 label 不参与内置降级判定."""
        cat = compose_bindable_catalog(
            ["zhipu"],
            [
                _cfg("GLM 5.2", "glm-5.3", exclude=True),
            ],
        )
        # glm-5.3 被 exclude 剔除；无关的内置 GLM 5.2 条目 label 不被降级
        glm52 = next(e for e in cat if e["model"] == "glm-5.2")
        assert glm52["label"] == "GLM 5.2"

    def test_degraded_fallback_label_second_collision_gets_vendor_suffix(self):
        """降级兜底名再撞 config label 时附 vendor 后缀保证可区分."""
        cat = compose_bindable_catalog(
            ["zhipu"],
            [
                _cfg("GLM 5.3", "my-glm"),
                _cfg("glm-5.3", "other-model"),
            ],
        )
        labels = [e["label"] for e in cat]
        assert len(labels) == len(set(labels)), labels

    def test_native_vendor_unknown_model_not_supported(self):
        """native 系对未知名（不在任何前缀族）不放行——default 是静默改写."""
        assert _zhipu_vendor().supports_model("my-private-ft") is False

    def test_native_vendor_own_prefix_supported_without_rule(self):
        """本族前缀名（无显式规则）放行，identity 由目录合成兜底."""
        assert _zhipu_vendor().supports_model("glm-9.9") is True

    def test_anthropic_unknown_model_still_passthrough(self):
        """真透传 vendor（anthropic）未知名仍宽容放行."""
        assert _anthropic_vendor().supports_model("my-private-ft") is True

    def test_copilot_explicit_mapping_hit_supported(self):
        """copilot 作用域显式映射命中的模型（含他族名）门控放行."""
        from coding.proxy.config.vendors import CopilotConfig
        from coding.proxy.vendors.copilot import CopilotVendor

        mapper = ModelMapper(
            [
                ModelMappingRule(
                    pattern="glm-5.3", target="claude-sonnet-4-5", vendors=["copilot"]
                )
            ]
        )
        vendor = CopilotVendor(CopilotConfig(), FailoverConfig(), model_mapper=mapper)
        assert vendor.supports_model("glm-5.3") is True
        # 他族名无显式规则仍不支持
        assert vendor.supports_model("glm-5.2") is False


def test_exhausted_bound_chain_error_message():
    """全链不可用的终态错误：流式/非流式同型 NoCompatibleVendorError，点明绑定模型."""
    from coding.proxy.routing.executor import _no_compatible_message

    msg = _no_compatible_message([], "glm-5.3")
    assert "glm-5.3" in msg
    assert "锁定" not in msg
    # 仅因模型不被认识而跳过：点明绑定模型，不套用「客户端/MCP 能力」文案
    only_model = _no_compatible_message(["a:model_not_supported"], "glm-5.3")
    assert "glm-5.3" in only_model and "客户端/MCP" not in only_model
    assert _no_compatible_message(["x:thinking"], None).startswith("当前请求包含")
    assert _no_compatible_message(
        ["a:model_not_supported", "b:thinking"], "glm-5.3"
    ).startswith("当前请求包含")
    assert _no_compatible_message([], None) == "无可用供应商层级"
