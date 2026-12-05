# Session Model Bind（会话级模型绑定）

> Dashboard Sessions 页「Model Bind」的设计与实现锚点：对运行中的 Claude Code 会话，在不打断任务执行的前提下切换实际所用模型；绑定模型的 vendor 故障时，按订阅状态顺序回退到其他 vendor 的同档模型。

## 1. 动机与可行性结论

原「Vendor Bind」只能把会话钉在某个供应商上，模型仍由客户端请求体决定。Model Bind 在此之上增加**会话级模型覆盖**：同一会话的后续请求统一改写为目标模型，跨系列切换（如 `claude-sonnet-4.6` → `glm-5.3`）亦支持。

可行性依据（隔离实例 + mock 上游实验，15/15 断言通过）：

- **绑定逐请求生效**：每个请求开始时 resolve 一次会话策略（[executor.py](../../src/coding/proxy/routing/executor.py) `execute_stream` / `execute_message` 入口），请求内 failover 沿用捕获值 → 改绑定对在途请求零影响、下一请求即时生效。
- **模型逐请求声明**：客户端每次请求携带 `model` 字段，各 vendor 的 `map_model` 逐请求解析 → 改写 `body.model` 即换 served model，无需会话重建。
- **响应透传无纠偏**：响应 `model` 字段原样回传，客户端不因「响应模型 ≠ 请求模型」中断会话。

## 2. 数据流（单请求）

```
/v1/messages
  → build_canonical_request（session_key 派生，compat/canonical.py）
  → resolve 会话策略（SessionPolicyResolver，锁内读内存索引）
  → 链路：链头 = policy.tiers（或绑定模型的目录归属 vendor），其后接其余 tier（订阅状态顺序）
  → [Model Bind] policy.model 非空 → 逐 tier 计算请求模型（model_level.plan_tier_model）：
      该 vendor 认识绑定模型 → 绑定名；否则按绑定档位换算为同档 Claude 名
  → tier 循环：能力门控 → tier_body = {**body, "model": 该 tier 请求模型}（shadow copy）
      → VENDOR_TRANSITIONS 转换通道 → vendor.map_model → 上游
```

![Model Bind 失败回退：一次绑定请求怎么走](../diagrams/model-bind-failover/model-bind-failover.svg)

关键语义：

- **归属 vendor 优先 + 同档回退**：绑定内置目录模型（如 `glm-5.4`）时，目录条目的归属 vendor（用户显式点名 vendor 时取点名顺序）置于链头优先承接；其后按订阅状态（Overview 拖拽顺序）接其余 tier。链头 vendor 出现 429 / 529 / 额度用光 / 熔断 / 限速时，沿用 Default 的 failover 机制（触发条件、熔断、cap error、health check 均复用）换下一个 tier，绑定本身不改写，链头恢复后下一请求自动回到它。
- **同档模型换算**（[model_level.py](../../src/coding/proxy/routing/model_level.py)）：链头之后的回退 tier 不认识绑定模型时（`supports_model` 为假），不再跳过，而是按绑定模型的档位（opus / sonnet / haiku）向它发该档位的 Claude 名，由其自己的 `model_mapping` 落到同档模型。逐 tier 规则：①链头 tier 认识绑定模型发原名，不认识则跳过（native 系 vendor 对未知名是 default 回退的静默改写，宁可跳过也不换模型作答）；②链头之后的回退 tier，档位已知时认识则发原名、不认识则发档位规范名（客户端同档则保留其具体版本），档位未知则发客户端原模型（等同 Default，不把无法识别的绑定名漏给回退 vendor，避免一个错误模型名累计健康 vendor 的熔断）；③无归属的自定义条目（`tiers` 留空）没有链头，只让认识该模型的 tier 接单，其余跳过。档位推断：claude-* 绑定按名字取档；其余模型以各档规范名（`LEVEL_CANONICAL`）和客户端模型名为探针，反查各 tier 的 `map_model_with_reason`，命中显式规则（exact / pattern，default 回退不算证据）且 target 等于绑定模型即得档位；多档同指同一目标时取客户端请求所在档，否则取最高档；反查不到则档位未知，回退 tier 收到客户端原模型（等同 Default）。**前提**：档位完全由 `model_mapping` 推出，默认配置里 zhipu 的 opus 档指向 `glm-5.2`、sonnet / haiku 档指向 `glm-5.1`，因此 `glm-5.4` 等未被任何映射指向的型号查不到档位；要让 GLM-5.4 对应 Opus，需在 `model_mapping` 里把 `claude-opus-.*` 的 zhipu 目标设为 `glm-5.4`（GLM-5.3-Flash 对应 Sonnet 同理）。例：`model_mapping` 把 opus 档落到 `glm-5.4` 时，绑 GLM-5.4 的会话在 zhipu 故障后，anthropic 收到 `claude-opus-4-8`；反向绑 Opus 的会话在 anthropic 故障后，zhipu 收到 `claude-opus-4-8` 并映射到 `glm-5.4`。
- **请求模型逐 tier 派生**：executor 对每个 tier 派生 `tier_body`（shadow copy），原请求体不被改写；用量落账的 `model_requested` 取实际发给接单 tier 的模型；`_log_model_drift` 以该模型为预期，档位换算属预期行为不告警，仅在上游换名或请求名命中映射 default 回退时告警；回退接单记 INFO `Model Bind fallback: bound=… tier … took over from … with model …`（来源取请求内失败的 tier，链头被熔断 / 限速 / 配额在 gate 跳过时取该链头）；用量落账的 `failover` / `failover_from` 与 Default 同口径，只反映请求内真实失败的 tier；自有解析语义的 vendor（Copilot、Anthropic 透传）不据静态映射预期判定漂移；dashboard Models 列展示真实 served 模型。
- **全链不可用**：所有 tier 均被熔断 / 限速 / 配额 / 模型门控跳过时抛 `NoCompatibleVendorError`（路由层转 400，文案点明绑定模型；仅因没有 vendor 认识绑定模型而跳过时单独成文）；最后一个 tier 返回的上游错误则原样透传，与 Default 一致。
- **运行时绑定纯内存态**：重启后回落默认路由（与 Vendor Bind 现状一致）；配置热切换（generation swap）时绑定经迁移保留——vendor 需仍在新链路、模型需仍在合成目录内，失效部分移除并在 `reset_runtime` 提示。标题前缀自动绑定（`title_vendor_bindings`）与手动绑定共用同一存储。
- **`count_tokens` 不同步覆盖**：透传路径非会话感知，token 估算可能与实际对话模型存在偏差（Claude Code 对其精度不敏感）。

## 3. 可绑定目录与配置（[config-reference.md](config-reference.md) 为参数权威）

下拉选项 = **内置 vendor 目录 ∪ pricing 行 ∪ `bindable_models` 显式条目**（三者均按激活 vendor 过滤），合成于 app 构建时（[model_catalog.py](../../src/coding/proxy/vendors/model_catalog.py)）：

```yaml
session_policies:
  # 可绑定模型显式定制层；空清单 = 不做定制（内置目录与 pricing 派生条目照常生效）
  bindable_models:
    - label: "Opus 4.6"          # UI 显示名（唯一）
      model: "claude-opus-4-6"   # 覆盖目标模型名（唯一）
      tiers: []                  # 留空继承内置目录归属值；非空覆盖
      exclude: false             # true = 剔除同名内置条目
```

- 合成规则：按 `model` 去重；config 同名条目覆盖 `label`/`tiers`（`tiers` 留空继承内置归属值），`exclude: true` 剔除内置同名条目；纯自定义条目原样保留（`vendor: custom`，tiers 留空 = 沿用全局链路顺序）。
- **pricing 派生条目**：vendor 在激活链且 model 以该 vendor 原生前缀族开头的已配价行即时进目录（tiers 归属该 vendor），填补内置目录的发版滞后：anthropic 的 `claude-*`（如 haiku-5-5、fable-5-2）与 native 系 vendor（zhipu/minimax/kimi/doubao/xiaomi/alibaba）的模型在 Models 页配价即入下拉；copilot / antigravity / gemini 等无前缀族的 vendor 行记的是上游回报名，不派生。与内置/config 同名时让位。
- **label 优先级**：`bindable_models` 显式 label > pricing 行 `label`（Models 页 Label 列，按 `offline_key` 归一后与目录条目互配，日期快照别名行的 label 同样生效）> 内置目录 label > model 名。
- **排序**：按归属 vendor 在激活链（`tiers`，即订阅状态页的 vendor 顺序）中的位次分组，组内按模型名解析的版本号降序（越新越靠前），同版本保持内置 → pricing → config 的合成顺序；归属 vendor 不在链上的中继条目与无归属的 custom 条目排最后。
- **下线（`pricing.*.online: false`）**：模型带 `offline` 标记——不进下拉，`PUT /api/session-vendor` 拒绝新绑（400，文案指明 offline）；executor 链头解析与热切换迁移消费含下线的全量清单（`get_known_models()`），已绑会话保留并继续由归属 vendor 优先承接（Sessions 页显示 `(off-list)`）；成本照常计价，identity 规则保留。
- **pricing 行不可删除**：Config 页与 `PUT /api/config`、CLI `config set` / `config reset` 对任何会使 (vendor, model) 行消失的保存一律拒绝（错误只带条数不回显值；`config import` 整体替换除外）。Config 页已保存行以「下线/上线」替代删除，vendor/model 只读，「恢复默认价格」保留自定义行。
- **identity 映射规则自动合成**：合成目录中 native 系 vendor（zhipu/minimax/kimi/doubao/xiaomi/alibaba）的模型在 app 构建时自动获得 `pattern=target=model` 规则（custom 条目按归属 tiers 或原生前缀族归属），无需手工配置，杜绝 ModelMapper default 回退静默改写；已被用户显式映射规则（exact/通配/正则）覆盖的模型跳过合成，用户规则优先。
- 未知名（不在任何原生前缀族，如自定义微调模型名）绑定到 native 系 vendor 需配套显式 `model_mapping` 规则，否则门控不放行（native 系对未知名的 default 回退是静默改写而非透传，不放行是刻意防错）；anthropic 真透传 vendor 对未知名仍放行。
- 合成目录外的模型无法通过 API 绑定（PUT 校验返回 400）。
- 内置目录是发版节奏的静态快照：新模型在 Models 页配价（pricing 行）即入下拉，或在 `bindable_models` 加自定义条目即时自救。

## 4. API 与 CLI

- `PUT /api/session-vendor`：body `{session_key, vendors?: [..], model?: "..."}`，至少一项；`model` 必须在合成目录（内置 ∪ pricing ∪ config）内且未下线（下线模型返回 400，文案指明 offline）；`vendors` 省略时沿用目录 entry 的 `tiers`。
- `GET /api/session-vendor`：bindings 增返 `model` 字段（无模型覆盖时为 `null`）。
- `DELETE /api/session-vendor/{session_key}`：清除整条运行时绑定（model + tiers 一并移除，恢复配置态策略备份）。
- `GET /api/status`：增返 `bindable_models` 数组（UI 选项源）。
- CLI：`coding-proxy session bind --key <k> --model <m>`（`--vendor` 语义不变，二者可组合）。

## 5. 实现锚点

| 模块 | 位置 | 变更 |
| --- | --- | --- |
| 模型目录 | `vendors/model_catalog.py` | 内置 vendor 目录常量 + `compose_bindable_catalog`（内置 ∪ config，exclude/覆盖/去重）+ `builtin_identity_rules`（自动 identity 规则）+ 原生前缀族 |
| 配置模型 | `config/session_policy.py` | `SessionPolicy.model` 可选字段；`BindableModel`（label/model/tiers/exclude）与 `bindable_models` 校验（label/model 唯一；空清单 = 关闭） |
| 解析引擎 | `routing/session_policy.py` | `upsert(..., model=None)`、`get_runtime_binding()`、`list_runtime_bindings()` 增返 model |
| 档位推断 | `routing/model_level.py` | `claude_level` / `infer_bound_level`（反查 model_mapping）/ `plan_tier_model`（逐 tier 请求模型）/ `LEVEL_CANONICAL`（各档规范名，测试钉在内置目录内） |
| 执行器 | `routing/executor.py` | `_resolve_effective_tiers` 链头 + 订阅顺序尾部；`_pinned_tier_names` 取目录归属 vendor 作默认链头；`_plan_bound_models` 逐 tier 请求模型，两入口派生 `tier_body`；failover / map 漂移 WARNING 与回退 INFO；`_apply_title_based_policy` 遇已有运行时绑定即跳过 |
| 路由 | `server/routes.py` | PUT 增 `model` 校验（合成目录）；GET/status 增返字段（含 vendor 归属） |
| Vendor 契约 | `vendors/base.py` + `antigravity.py`、`native_anthropic.py`、`copilot.py` | `BaseVendor.map_model_with_reason` 扩展点（默认恒等 + "vendor"）；`supports_model` 门控判定（前缀族 + exact/pattern 命中） |
| UI | `server/dashboard.py` | Vendor Bind 列 → Model Bind；选项来自合成目录并按 vendor optgroup 分组；Default = 清除整条绑定；vendor-only 绑定（CLI/旧 API 建立）以 `Default (vendor: …)` 标注可见 |
| CLI | `cli/__init__.py` | `session bind --model`、`session list` 显示 model |

## 6. 已知边界与风险

| 风险 | 处置 |
| --- | --- |
| ModelMapper default 静默改写原生模型名 | 目录内模型自动获得 identity 规则（构造期合成）；目录外自定义条目按 tiers/前缀族兜底合成 + executor map 漂移 WARNING |
| 内置目录滞后于上游新模型 | 发版补目录为补给线；native vendor 新模型配价（pricing 行）即入目录；自定义条目即时自救（自动 identity 规则）；identity 透传保证「发什么是什么」，无静默错路由 |
| 删除 pricing 行导致已绑会话在热切换时被丢弃 | pricing 行不可删除（服务端 `_plan` 校验 + Config 页去删除），退役走 `online: false` 下线：下拉隐藏但目录保留，已绑会话继续路由 |
| 绑定模型的 vendor 故障（429 / 529 / 额度用光 / 熔断） | 按订阅状态顺序回退到其他 vendor 的同档模型（见 §2），绑定保留、恢复后自动回切；全链不可用时 `NoCompatibleVendorError`（流式/非流式同型） |
| 回退使流量与成本外溢到其他订阅（如 GLM 故障转到 Claude 订阅） | 预期行为（可用性优先）；回退接单有 INFO 日志，Sessions 页 Models / Vendors 列显示真实接单 vendor 与模型 |
| 档位反查不到（自定义模型名、`model_mapping` 未覆盖，含默认配置下的 `glm-5.4`） | 回退 tier 收到客户端原模型，行为等同 Default；需要同档对应时补一条 `model_mapping` 规则 |
| 无归属自定义条目（`tiers` 留空）与点名 vendor 都不认识该模型 | 不认识的 tier 被跳过并记 `model_not_supported`；没有任何 vendor 认识时报错点明绑定模型 |
| CC 辅助调用（如 haiku 标题探测）同样被改写为绑定模型 | 沿用既有语义；回退时随绑定档位走，偏贵时可改为「不高于绑定档位」 |
| 标题自动绑定覆盖手动绑定（compat TTL 24h 过期重触发） | `_apply_title_based_policy` 先查 `get_runtime_binding`，存在即跳过 |
| 跨供应商 thinking signature / cache_control 残留 | `VENDOR_TRANSITIONS` 通道按方向注册；无通道方向原样透传，可能上游 400 → 走 semantic failover；跨系列放开前需补通道并实测 |
| 跨模型切换 prompt cache 失效（成本跳变） | 预期行为：切换即重建缓存，dashboard 成本列天然反映 |
| context window 差异无预检 | 上游报错走 failover 链，全部失败则该轮报错（会话不丢，可重试） |
| 绑定重启丢失 | 内存态现状（热切换经迁移保留，见 §2）；持久化属独立增强 |

## 7. 测试锚点

- `tests/test_model_catalog.py`：目录合成矩阵（激活过滤/覆盖/exclude/去重/label 冲突降级/空清单关闭）、pricing 派生（native 过滤/激活过滤/去重/下线标记/identity 规则）、identity 规则合成（内置/custom/前缀族兜底/用户规则优先）、`supports_model` 判定矩阵、executor 链头 + 尾部链路与逐 tier 模型换算（门控不再按模型跳过 tier）。
- `tests/test_model_level.py`：档位推断（claude 名取档含旧式命名、反查 model_mapping、default 回退不算证据、多档同指取舍）、逐 tier 请求模型计划、规范名在内置目录内的守护。
- `tests/test_session_aware.py`：resolver model 语义（upsert / get_runtime_binding / list）、空 tiers 继承配置策略顺序、`bindable_models` 配置校验（唯一性 / 非空）。
- `tests/test_router_executor.py`：`TestModelBindFailoverRealVendors`（真实 vendor 类 + 默认映射：无归属自定义条目不被改写、归属 vendor 429 不漏自定义名、链头熔断回退日志、Antigravity 不收原名、Copilot 回退不误报漂移）；`TestModelBindFailover`（429 / 529 / 额度文案回退、反向回退、熔断跳过、流式回退、链序跟随订阅顺序、全链失败、不可回退错误、档位未知、无绑定对照、落账模型口径、drift 不误报、回退 INFO）；模型覆盖注入（shadow copy、绑定按原 session_key 命中、客户端原始模型名留存于 INFO 日志）、在途请求不受绑定变更影响（流式 / 非流式）、failover 接单与映射改写的漂移告警、配置策略携带 model、标题自动绑定避让。
- `tests/test_app_routes.py`：`PUT/DELETE/GET /api/session-vendor` 路由级校验（含 model 分支、合成目录、下线模型拒绑、清单为空、vendors 非列表）、`/api/status` 的 `bindable_models`（下线模型过滤）与热切换迁移保留已绑下线模型。
- `tests/test_config_service.py`：pricing 行不可删除（删除 / 改名 / 恢复默认丢行拒绝，新增与 `online` 开关放行，错误不回显值）。
- `tests/test_dashboard_config_tab.py`：Config 页 Pricing 表（已保存行无删除、vendor/model 只读、下线/上线、恢复默认价格保留自定义行）。
- `tests/test_config_loader.py`：默认清单来自 `config.default.yaml` 的加载守护。
- `tests/test_cli_usage.py`：`session bind --model/--vendor` payload 与缺参退出码。
