# Issue 处理档案

> 维护已处理过的 Issue 摘要（问题描述、表因根因、处理方式、后续防范、同类问题影响与处理注意事项），便于同类问题的跨上下文处理。识别相同 Issue 时应在原条目追加复盘，避免同 Issue 多处维护。

> ID 全文唯一递增，索引行与详情块均按 ID 升序；同 Issue 增量更新既有条目，不重复登记。

---

## 头部索引

| ID | 标题 | 状态 | 完成时间 | 详情 |
| --- | --- | --- | --- | --- |
| I-001 | YAML 配置面整体迁移至 Dashboard Config 页（config.db + 热切换 + 密钥加密） | ✅ 已完成 | 2026-11-14 | [详情](#I-001) |
| I-002 | `coding reset` 误清配额窗口用量（Dashboard 配额百分比归零且不自愈） | ✅ 已完成 | 2026-09-10 | [详情](#I-002) |
| I-003 | Session 标题豁免前缀对 `[Session]` 兜底标题不生效（豁免仅 Level 1 生效） | ✅ 已完成 | 2026-07-02 | [详情](#I-003) |
| I-004 | Zhipu 529 过载重试退避非单调（对齐 429 指数退避语义） | ✅ 已完成 | 2026-06-30 | [详情](#I-004) |
| I-005 | streaming usage parse failed: 'NoneType' object has no attribute 'get' | ✅ 已完成 | 2026-04-28 | [详情](#I-005) |
| I-006 | anthropic 400: `tool_use` ids were found without `tool_result` blocks immediately after | ✅ 已完成 | 2026-04-27 | [详情](#I-006) |
| I-007 | count_tokens 路由 `AttributeError: 'ZhipuVendor' object has no attribute 'name'` | ✅ 已完成 | 2026-05-11 | [详情](#I-007) |
| I-008 | Gemini embedding 透传至 Vertex AI 上游返回 `request body doesn't contain valid prompts` | ✅ 已完成 | 2026-05-13 | [详情](#I-008) |
| I-009 | Dashboard Sessions 页 `Tokens` 列漏算缓存 Token | ✅ 已完成 | 2026-05-16 | [详情](#I-009) |
| I-010 | Zhipu vendor 间歇性 `[1210][API 调用参数有误]` 拒绝（诊断阶段） | ✅ 已完成 | 2026-05-26 | [详情](#I-010) |
| I-011 | Antigravity 桌面 2.32.1 模型流绕过 `CLOUD_CODE_URL` 通道（前端只见控制面调用次数，无模型/Token 指标） | ✅ 已完成 | 2026-11-16 | [详情](#I-011) |
| I-012 | Dashboard 供应商行拖拽在列表外松开后卡死（行停在半透明，列表不再刷新） | ✅ 已完成 | 2026-11-24 | [详情](#I-012) |
| I-013 | Dashboard 无用量数据时第二次刷新起抛 TypeError（图表空态替换掉 canvas 后未恢复） | ✅ 已完成 | 2026-11-24 | [详情](#I-013) |
| I-014 | Model Bind 下拉缺 GLM 5.4（pricing 与调用记录已有，但内置目录停在 GLM 5.3） | ✅ 已完成 | 2026-11-27 | [详情](#I-014) |
| I-015 | Dashboard 编辑 Model Calling 并行度时轮询提交半截输入、每次编辑连发两个 PUT | ✅ 已完成 | 2026-11-27 | [详情](#I-015) |
| I-016 | Overview 分布卡图形区下限 250px 高过 3 行订阅卡，订阅卡底部留白 81px（下限改为 180px，两卡等高） | ✅ 已完成 | 2026-11-28 | [详情](#I-016) |
| I-017 | Antigravity 透传会话在 Sessions 页 Title 列恒为「–」（gateway 只旁路记账、从不写标题，改为从首个 user 回合的 `<USER_REQUEST>` 内文成题） | ✅ 已完成 | 2026-12-03 | [详情](#I-017) |
| I-018 | Model Bind 绑定会话在绑定模型的 vendor 故障时不回退（429 直接透出、熔断时 400）；改为归属 vendor 优先、按订阅状态顺序回退到其他 vendor 的同档模型 | ✅ 已完成 | 2026-12-04 | [详情](#I-018) |
| I-019 | 启动自动登录只读 legacy flat 字段，vendors 列表格式下永不触发；托管启动（非 TTY）不再弹浏览器 OAuth | ✅ 已完成 | 2026-12-05 | [详情](#I-019) |
| I-020 | Google reauth 回调等待在事件循环内同步阻塞（POST /api/reauth/google 可致整个代理卡死）；改 asyncio 回调服务器 + 超时，授权链接 / 设备码回传 Dashboard 与 CLI | ✅ 已完成 | 2026-12-05 | [详情](#I-020) |
| I-021 | tokens.json 非原子写且 CLI 与 server 持有过期快照互相覆盖；写前重读合并 + 0600 临时文件 os.replace | ✅ 已完成 | 2026-12-05 | [详情](#I-021) |
| I-022 | Overview 拖拽排序 / 并行度内联编辑仅内存态重启即丢；运行时调整写穿 config.db 的 tiers / vendors（不换代） | ✅ 已完成 | 2026-12-05 | [详情](#I-022) |
| I-023 | 配置连续误操作无法回滚；config.db schema v2 新增 config_history，变更历史 + 回到此版 / 撤销一键回滚 | ✅ 已完成 | 2026-12-05 | [详情](#I-023) |
| I-024 | 非 loopback 部署管理面只有本地 admin token；server.remote_admin=deny/token 按远程判定管控 Dashboard 与管理 API | ✅ 已完成 | 2026-12-05 | [详情](#I-024) |
| I-025 | 发布手册仍按已删除的 promote.yml 编写，另有 4 处断链 / 断锚；按现行单一流水线重写 | ✅ 已完成 | 2026-12-05 | [详情](#I-025) |
| I-026 | 订阅状态面板 Claude 被动采集真机回访（部署后回访）；v0.6.17 实测三家在位，Claude 行按预期等待首个订阅请求 | ✅ 已完成 | 2026-12-05 | [详情](#I-026) |
| I-027 | 合盖睡眠后熔断迟迟不到期，开盖仍报 400「无可用供应商层级」；熔断 / 限速 / 配额 / token 过期改用计入睡眠的时钟 | ✅ 已完成 | 2026-12-17 | [详情](#I-027) |
| I-028 | Sessions 页标题被 Orca 注入模板占位（上下文续接、派发 worker、跨 Agent 交接、记忆整理等）；推导器加 Orca 拆包，历史 39 条按转录回填 | ✅ 已完成 | 2026-12-21 | [详情](#I-028) |
| I-029 | 全仓审计复现的 11 个缺陷：流式中途换家、缓存 token 算两遍、非流式成功不记成功、坏配置值挡住启动等；按缺陷分提交修复 | ✅ 已完成 | 2026-12-27 | [详情](#I-029) |
| I-030 | 删掉两批没用或重复的函数、字段、旧名字、`copilot_urls` 垫片和包入口转发；从包入口导入的写法要改成子模块全路径 | ✅ 已完成 | 2026-12-27 | [详情](#I-030) |
| I-031 | 锁文件里 7 个包共 65 条公开漏洞；逐包升级，`uv lock -P` 不写版本时会为了保住旧依赖停在旧版本 | ✅ 已完成 | 2026-12-28 | [详情](#I-031) |

---

<a id="I-001"></a>
## I-001：YAML 配置面整体迁移至 Dashboard Config 页（config.db + 热切换 + 密钥加密）

**问题描述**

用户要求把 `config.default.yaml` 及相关配置项全部迁移到 `http://localhost:3392/dashboard?tab=config` 页管理，YAML 不再承载配置；密钥在显示与存储侧保密。原配置链路存在四类结构性风险：默认值多写漂移（Pydantic 默认 ≠ YAML 默认）、首启整份复制导致用户配置冻结在旧版本、管理 API 无鉴权可被跨站/同机进程滥用、密钥明文散落在 YAML 与 `${VAR}` 展开结果中。

**表因根因**

配置读取（loader 深合并 + env 展开）、运行时装配（create_app 一次性快照）、持久化（无）三者耦合：所有字段在进程启动时按值拷贝进 vendor/CB/QG 对象，任何在线修改都无从落地；而 `_ensure_user_config` 首启复制又把包内默认固化成用户文件，后续版本的新增 pricing/vendors 永远到不了存量用户。

**处理方式**

新增 `$CODING_PROXY_HOME/config.db`（sqlite3 0600、secure_delete、per-section revision 乐观并发）作为唯一配置存储：`config.default.yaml` 退化为随包基线，存储只保存与默认 diff 后的最小覆盖（dict 递归、vendors 按 vendor 类型整 dict、list 整表替换），未触碰的 section 跟随包升级。密钥按稳定路径独立存表，Fernet 加密（master.key 0600 / env 覆写 + key_check canary），HTTP 侧只写不读（keep/set/clear/default_env），vendor 目标地址（base_url/token_url）变更自动清空关联密钥，HTTP 写入含 `${` 的字面量一律拒绝（杜绝 env 外带原语）。生效走进程内 generation swap（`server/generations.py`：preflight 构建 → lifespan 独立 task → 原子切换 → 旧代排空 600s），listener 不关、长流跑完、失败保留旧代并回退 degraded 模式。管理面加双 L 防护（L1 全局跨站/Origin 拦截、L2 Host 白名单 + 本机 IP + allowed_hosts）与 admin token（`X-Coding-Proxy-Admin` 头，非常量时间比较；uvicorn `proxy_headers=False` 防 XFF 伪造 loopback）。迁移侧：首启一次性导入 `-c`/home 下 YAML，等价门（新旧 loader 产物 ProxyConfig 全等，含 ¥ 币种 PrivateAttr）不过则不建库、legacy 只读运行；源文件不改名，marker 记 sha256，漂移即拒启。CLI 新增 `config path/export/import/set/reset/set-secret/token`，bootstrap 字段（host/port/logging/database/token_store_path）只读展示、仅 CLI 可改。

**后续防范**

- 改任何「复位/重载」类语义前，先枚举状态机每条转移的附带副作用（同 I-00x 教训，本次 generation swap 的 reauth 交接即按此逐 provider 排查）。
- 密钥相关接口的错误响应必须 `errors(include_input=False)` + `hide_input_in_errors`，并拒绝控制字符（C0/C1/DEL）——否则密钥可经 422 回显或 SSE 错误流外泄（集成评审实测复现后修复）。
- 默认值只能有一个事实源；新增默认字段时同步跑 `test_config_ui_registry` 覆盖门与 native_api 双写守护测试。

**Follow-up Issues**

#282 auto-login 读 legacy 字段失效 · #283 Google reauth 阻塞事件循环 · #284 tokens.json 非原子写/丢更新 · #285 Overview 运行时调整不持久化 · #286 配置修订历史与回滚 · #287 非 loopback 管理面强鉴权 —— 六项已于 v0.6.19 全部收口（I-019 ~ I-024）。

**同类问题影响**

loader/search 链、`_ensure_user_config`、`create_app` 默认参数、`usage --db`（本次顺带修复）、所有读 `~/.coding-proxy` 字面量路径的代码（统一改由 `config/home.py::proxy_home()` 推导，可用 `CODING_PROXY_HOME` 隔离/多实例）。处理时注意：旧 YAML 的 legacy flat 字段与 alias key（anthropic/zhipu）按原样保留进存储（auto-login 仍读 legacy 字段，行为不变，修复列入 follow-up issue）。

---

<a id="I-002"></a>
## I-002：`coding reset` 误清配额窗口用量（Dashboard 配额百分比归零且不自愈）

**问题描述**

执行 `coding-proxy reset`（含 `-v anthropic,zhipu` 形态）后，Dashboard「供应商状态」卡片里 zhipu 的「1d配额 45%」徽章掉到 **0%**，且不会随时间恢复。用户预期该指令只复位熔断等异常状态，不应触碰额度记录。

**表因**

`/api/status` 的 `quota_guard.usage_percent` 由 `QuotaGuard.get_info()` 从内存字段 `_total` 计算，reset 后 `_total` 为 0。

**根因**

`QuotaGuard.reset()`（`routing/quota_guard.py`）把**状态机复位**与**用量计数清零**两件正交的事耦合在了一个方法里：

```python
self._transition_to(QuotaState.WITHIN_QUOTA)
self._entries.clear()   # ← 连带清空滑动窗口
self._total = 0         # ← 用量归零
```

之所以「不自愈」，是因为窗口基线 `load_baseline()` 的**唯一**调用点在 `server/app.py` 的 lifespan 启动钩子里 —— 进程运行期间不会再回填，只能靠新请求从 0 重新累加。文档口径（`cli-reference.md` / `api-reference.md`）自始至终只承诺「配额守卫**状态** → WITHIN_QUOTA」，从未声明会清空用量，**实现与契约不一致**。

CLI `reset` 只是 `POST /api/reset` 的瘦 HTTP 客户端，`/api/reset` 又对全部 tier 调 `quota_guard.reset()` + `weekly_quota_guard.reset()`，故 CLI 与 API 两条路径同时中招。

**处理方式**

在 `QuotaGuard.reset()` 中删除 `_entries.clear()` / `_total = 0` 两行，只保留 `_transition_to(QuotaState.WITHIN_QUOTA)`（该方法本身已负责清 `_cap_error_active` 并还原 `_effective_probe_interval`）。**单一事实源修复**：CLI、`/api/reset`、Dashboard 新增的「状态复位」按钮三条路径自动同时受益，无需各自加 `--keep-quota` 之类开关。

语义取舍：用量确已超过 `budget × threshold` 时，复位后守卫**保持** `QUOTA_EXCEEDED`（即「点了没反应」）。这是**如实**行为 —— 宁可不放行，也不伪造用量数字；但仍会清除 cap 错误卡死标志（`_cap_error_active`，正是 5h 限额型 vendor 的主要卡死来源）并把被 `Retry-After` 拉长的探测间隔还原为默认值。

**评审回归（PR #279）**：初版修复让 `reset()` 无条件 `_transition_to(WITHIN_QUOTA)`，用量仍超阈值时下一次判定再回落 `QUOTA_EXCEEDED` —— 而该回环会把 `_last_probe` 刷成当前时刻，令探测恢复凭空推迟一个 `probe_interval`（默认 300s），反复点击「状态复位」可**无限饿死探测**（旧实现清零用量，不存在此回环）。教训：**改「复位」语义时必须检查状态机每条转移的附带副作用**（`_transition_to` 不是纯赋值，EXCEEDED 分支带 `_last_probe = now`），修复后的 `reset()` 在用量仍超阈值时只清 `_cap_error_active` 与 `_effective_probe_interval`、不触发任何状态转移；补 `test_reset_does_not_delay_probe_when_over_budget`（mock 时钟断言探测点不被推后）与 `test_reset_still_clears_cap_stall_when_over_budget` 两条回归用例。

**后续防范**

- **写操作测试须补「不误伤其他运行时状态」守卫断言**：`tests/test_app_routes.py::test_tier_order_preserves_quota_guard` 早已是这一范式的样板，但 `/api/reset` 侧长期缺失同类断言，缺陷才得以潜伏。新增写端点时，除「改了什么」外必须同时断言「没改什么」。
- **警惕「状态机复位」与「计数清零」的耦合**：`reset()` 这类命名天然模糊。凡是同时持有状态字段与累计计数的组件（`CircuitBreaker` 的 `_failure_count` 属于状态、`QuotaGuard` 的 `_total` 属于观测数据），复位语义须显式区分二者。
- **旧测试固化了错误行为**：`test_reset_clears_all_state` 曾断言 `window_usage_tokens == 0`，等于把缺陷写成契约。修复时应先让新测试在旧实现下 FAIL，确认其真正咬住缺陷。

**同类问题影响与处理注意事项**

- **不可用线上进程验证**：`/api/reset` 会永久抹掉运行中进程的配额基线（直到重启）。验证须另起隔离实例（独立端口 + `/tmp` 数据库），严禁对用户正在使用的代理进程执行 reset。
- **`weekly_quota_guard` 复用同一个类**，修复自动覆盖周级守卫，无需单独处理。
- **`-v` 的重排序语义未变**：`-v` 仍是「提升/替换 N-tier 链路顺序」，不是「只复位这几个 vendor」的过滤器；Dashboard 按钮走无 body 路径，因此不触碰优先级。

**关联缺陷（同批修复）**

Dashboard 的「限速中」徽章读 `rlInfo.limited`，而后端 `VendorTier.get_rate_limit_info()` 产出的键是 `is_rate_limited` —— 键名不匹配导致该徽章**从未渲染过**，Rate Limit 异常态在 UI 上完全不可观测。已同步修正为 `rlInfo.is_rate_limited`。

---

<a id="I-003"></a>
## I-003：Session 标题豁免前缀对 `[Session]` 兜底标题不生效（豁免仅 Level 1 生效）

**问题描述**

用户在 `session_policies.title_exempt_prefixes` 配置中加入 `"[Session]"`，期望过滤掉 `[Session] claude-opus-4-8` 这类不预期标题（此前已用同机制成功豁免 `Write the title in the language ...` 注入式 Prompt）。但配置后无效——`[Session] claude-opus-4-8` 仍被写入 Session 标题。

**表因**

`[Session] claude-opus-4-8` **不是用户输入**，而是标题提取 Level 4 元数据兜底（`_extract_title_from_metadata`，`f"[Session] {request.model}"`）的产物。用户误以为它来自 user 文本，故尝试用 `title_exempt_prefixes` 豁免。

**根因**

`_extract_session_title`（`routing/executor.py`）采用 4 层回退，但 `exempt_prefixes` **仅在 Level 1**（`_extract_title_from_user_text`）消费——这是原始设计：v0.5.2a1 #265 引入该配置时仅覆盖 L1，docstring 明写「Level 2/3/4 不参与豁免」。Level 2/3/4 的合成标题（`[Tool output]` / `[N Image]` / `[Tool call]` / `[Session]`）完全不查询豁免名单。故用户配的 `"[Session]"` 只进到 L1，对 L4 兜底标题毫无作用——这是「配了却不生效」的根本原因，**非配置错误**。

**处理方式**

在 `_extract_session_title` 编排层引入 `_is_exempt` 闭包，对 L1/L2/L3/L4 每层候选统一做大小写敏感 `startswith` 拦截，命中则向下一层回退、全豁免返回空串。返回空串触发调用方 `if title:` 跳过写库，标题保持空，待后续请求带真实 user 文本时经 `update_empty_session_title` 回填。L1 内部「逐条消息跳过」语义不变，外层闭包作一致性兜底；并补入参空串前缀防御。**默认行为零影响**（不添加前缀则不豁免）；**不**把合成前缀塞进默认 config，避免误杀正常 `[Tool output]` 标题。新增 8 个回归测试（含 mock recorder 验证写库跳过）。

**后续防范**

- **新增合成兜底标题须纳入豁免链路**：未来若在 L2/L3/L4 增加新的 `f"[Xxx] ..."` 合成标题，编排层的 `_is_exempt` 自动覆盖（无需改子函数），但应在 `config.default.yaml` 注释里补充示例前缀，提示用户可豁免。
- **空串前缀恒真陷阱**：`"".startswith` 恒真会豁免一切。配置层 field_validator、构造器、模块函数入参已三重过滤，任何新增的 startswith 豁免/绑定逻辑都须保留空串防御。

**同类问题影响与处理注意事项**

- **`[Session] <model>` 触发条件**：请求无可提取的 user TEXT / TOOL_RESULT / IMAGE / tool_names，只剩 model 字段（典型如首条消息全是 `<system-reminder>` 噪声、或仅 assistant 消息的续接请求）。排查此类标题应优先确认请求体内容，而非怀疑配置。
- **豁免语义边界**：豁免 =「跳过该候选、继续向下一层回退」，非「替换为别的标题」。L4 是最后一层，被豁免只能落到空串；依赖标题触发 `_apply_title_based_policy` 供应商自动绑定的场景，空标题不会触发绑定（预期副作用，语义自洽）。
- **不要把合成前缀写进默认配置**：`[Tool output]` 等对用户有信息量，默认豁免会造成正常工具结果摘要标题消失的回归。

---

<a id="I-004"></a>
## I-004：Zhipu 529 过载重试退避非单调（对齐 429 指数退避语义）

**问题描述**

cc 调用 zhipu 返回 529 过载触发重试时，延迟序列呈非单调形态（实测 `418.8ms → 1857.7ms → 961.6ms → 3769.7ms`，第 3 次反而短于第 2 次），不像 429 那样呈现干净的指数退避。

**表因**

`src/coding/proxy/routing/retry.py::calculate_delay` 的兜底抖动为 **Full Jitter**：`delay = random.uniform(0, ceiling)`，每次延迟是 `[0, ceiling]` 区间均匀随机值，本质非单调。实测值逐项精确匹配 `attempt 0/1/2/3` 的 `uniform(0,1000)/(0,2000)/(0,4000)/(0,8000)`。

**根因**

关键认知修正：429 与 529 在代码层面**早已共用同一退避路径** `ZhipuVendor._compute_retry_delay_from_headers`（`vendors/zhipu.py:230-247`），并非"两套规则"。感知差异来自两个因素叠加：

1. **服务端响应头不对称**：429（限流）响应通常携带 `Retry-After` 头 → 走确定性 server-guided 路径（`retry_after * 1.1`），看起来"干净递增"；529（过载）响应通常**不携带**该头 → 落入 Full Jitter 兜底分支。
2. **Full Jitter 本身非单调**：即使 429 也一样，只是 429 多数情况有 `Retry-After` 遮蔽了该问题。

故真正修复对象是共享的抖动策略，而非给 529 单独加逻辑。

**处理方式**

将 `calculate_delay` 从 Full Jitter 改为 **Equal Jitter**（AWS M. Brooker, "Exponential Backoff And Jitter," 2015）：

```
temp  = min(initial * backoff^attempt, max)
delay = temp/2 + random.uniform(0, temp/2)      # [temp/2, temp]
```

Zhipu 配置下区间变为 `[500,1000] → [1000,2000] → [2000,4000] → [4000,8000]`，相邻区间仅边界相切，延迟几乎必然单调非递减；保留抖动以防惊群；429/529 同步受益；`retry-after` 优先级链不动。同步更新 `retry.py` / `zhipu.py` 共 4 处 "Full Jitter" docstring，新增 `tests/test_retry.py` 独立单元测试与 `test_zhipu.py::test_529_equal_jitter_delay_in_expected_band`。

**后续防范**

- **单调性是配置相关的弱保证**：依赖 `backoff_multiplier >= 2.0` 且未触及 `max_delay_ms` 封顶。封顶后（`initial*2^attempt >= max`）各 attempt 区间退化为同一 `[max/2, max]`，单调性丧失。当前 Zhipu `max_retries=4` 触及不到，但未来调参须注意。函数 docstring 已写明此契约边界。
- **诚实权衡（Brooker 反方观点）**：Brooker 2015 分布式吞吐基准显示 Full Jitter 优于 Equal Jitter。但本场景是单代理（CC）低并发过载恢复，诉求是可解释性（日志递增可预测）而非分布式吞吐最优，CC 并发量级远未达"海量"，差异在噪声内。若未来观测到并发过载下的惊群回归，应优先要求 server 提供 `retry-after` 或评估 Decorrelated Jitter，而非回退 Full Jitter。

**同类问题影响与处理注意事项**

- **双 `RetryConfig` 死代码（重要遗留债）**：仓库存在两个 `RetryConfig`——`routing/retry.py:25`（活跃 dataclass，仅 Zhipu 用）与 `config/resiliency.py:15`（Pydantic 死代码，`config/routing.py:285` 注册为 `retry` 字段但 `VendorTier.retry_config` 从未赋值，全仓库 `grep "retry_config="` 为空）。`docs/arch/routing.md:22` 与 `config-reference.md:95` 引用了不同的 `RetryConfig`，构成认知陷阱。本次修复**未触碰**死代码（超出范围），后续应单独清理。这也是本次"为何选方案 A（直改 `calculate_delay`）而非方案 B（加可配置 jitter_strategy 字段）"的决定性理由——方案 B 会扩大 schema 与运行时的裂缝。
- **`calculate_delay` 唯一消费者确证**：经全仓库 grep，仅 `vendors/zhipu.py:247` 调用（`routing/__init__.py` 仅 re-export，`tier.retry_config` 字段未激活）。修改其抖动策略爆炸半径仅限 Zhipu，安全。
- **测试缺口已补**：修复前 `calculate_delay` 无任何独立单元测试（仅通过 zhipu 集成测试间接覆盖，且那些测试要么禁用 jitter、要么走 retry-after 路径），现已新建 `tests/test_retry.py`。

---

<a id="I-005"></a>
## I-005：streaming usage parse failed: 'NoneType' object has no attribute 'get'

**问题描述**

OpenAI 兼容 SSE 流式响应过程中，单次请求日志反复刷出数十条 WARNING：

```
WARNING streaming usage parse failed: 'NoneType' object has no attribute 'get'
```

警告本身被上层 `try/except` 吞掉不影响主链路，但日志噪声严重，且每帧都丢失了 usage 累加。

**表因**

`StreamingUsageAccumulator.feed` 调用 `parse_usage_from_chunk` 解析 SSE chunk 时抛出 `AttributeError`。

**根因**

`src/coding/proxy/routing/usage_parser.py::parse_usage_from_chunk` 中 Anthropic message_start 与 Anthropic message_delta / OpenAI 两条分支都使用了脆弱的判空模式：

```python
if "usage" in data:        # 仅判断 key 存在
    u = data["usage"]      # 但值可能是 null
    u.get("output_tokens", 0)  # AttributeError
```

部分上游（含某些 OpenAI 兼容供应商）在中间 chunk 显式发送 `"usage": null` 占位帧，`in` 检查通过但取出的是 `None`。

**处理方式**

将两处 guard 统一改为 `u = container.get("usage"); if isinstance(u, dict):`，既排除缺省也排除 null，并顺手移除内部冗余的 `if isinstance(u, dict):` 包装层（已被外层 guard 覆盖）。同时新增三个回归用例覆盖 `data.usage = null` / `message.usage = null` / null 帧后跟有效帧三种场景。

**后续防范**

- 解析外部 SSE / JSON 结构时, 不要单独使用 `if key in data` 作为安全 guard, 应统一采用 `value = data.get(key); if isinstance(value, dict):` 的双重保护, 同时排除缺省与显式 null。
- 对 try/except 包裹的 WARNING 路径要保持警觉: 异常被吞不代表无害，重复刷屏的同类警告往往暗示防御性 guard 过窄，需要回溯至根因修复，而非依赖 except 兜底。

**同类问题影响与处理注意事项**

- 本仓库内 `parse_usage_from_chunk` 的 Gemini `usageMetadata` 分支 (line ~219) 已经使用 `isinstance(um, dict)` 防御, 不受影响, 可作为参考实现。
- 检查其他解析器 (如 routing / vendor adapter 层) 是否还有 `if "key" in data: v = data["key"]; v.get(...)` 这种模式, 必要时同步加固。

---

<a id="I-006"></a>
## I-006：anthropic 400: `tool_use` ids were found without `tool_result` blocks immediately after

**问题描述**

zhipu → anthropic 通道流式请求偶发 400, 错误形如:

```
WARNING anthropic stream error: status=400 body=...
  messages.3: `tool_use` ids were found without `tool_result` blocks immediately after: toolu_normalized_2.
INFO  Failover: anthropic → zhipu (reason: HTTP 400)
INFO  Tier zhipu stream succeeded (took over from failed tier: anthropic)
```

同一请求伴随 `Applied transition channel zhipu → anthropic: rewritten_N_srvtoolu_ids, misplaced_tool_result_relocated, stripped_M_thinking_blocks` 的 adaptations 但**没有 `orphaned_tool_use_repaired`**, 即转换层主观上认为已配对、但 Anthropic 仍判定结构不合规。Failover 至 zhipu 后请求成功, 证明上游消息体本身没有损坏, 问题出在 zhipu→anthropic 通道转换过程引入了不一致。

**表因**

`src/coding/proxy/convert/vendor_channels.py::_rewrite_srvtoolu_ids` 在单遍循环中同时承担 Case A (assistant 端 `server_tool_use` → `tool_use` 与 `srvtoolu_*` ID 重写) 与 Case B (任意位置 `tool_result.tool_use_id` 同步重写)。Case B 依赖 `id_map` 已被 Case A 填入。

**根因**

Zhipu GLM-5 流式响应偶发将 inline `tool_result` 块输出在**对应的 `server_tool_use` 块之前** (同 assistant content 内乱序), 或将 `tool_result` 放在更早的 user 消息中而对应 `tool_use` 在更晚的 assistant 消息。两种乱序下, 单遍扫描遍历到 `tool_result` 时 `id_map` 还是空 → `tool_result.tool_use_id` 不被改写, 停留在 `srvtoolu_X`; 随后 Case A 把对应 `tool_use.id` 改写为 `toolu_normalized_N`。

后续 `enforce_anthropic_tool_pairing` Step A 提取这条 misplaced tool_result 时使用**旧 ID** 作为 `extracted_tool_results` 字典 key, Step F 用新 ID 去查 → 不命中 → 走 `existing_result_ids` 分支, 因为相邻 user 的 tool_result 已经被改写到新 ID, 该 uid 命中 `existing_result_ids` 被 continue 跳过, 于是 enforce 错误地认为完成配对、不产生 `orphaned_tool_use_repaired` 标签, 而被默默丢弃的 misplaced tool_result 本应填补到的 user 槽位实际上**仍然缺位**。最终 body 中某条 assistant 的 tool_use 在下一条 user 中找不到对应 tool_result → Anthropic 400。

**处理方式**

1. `_rewrite_srvtoolu_ids` 改为**两遍扫描**: Pass 1 仅遍历 assistant 消息收集 `id_map` (按 assistant 出现顺序分配, 保持序号兼容性); Pass 2 全量遍历改写任意 `tool_result.tool_use_id`。以"先建表、后改写"的次序消除时序耦合。
2. 在 `enforce_anthropic_tool_pairing` 主循环末尾追加独立 helper `_enforce_pairing_sanity_pass`, 仅做检测+合成 `is_error=True` 占位 (不剥离、不重定位), 命中追加 `pairing_sanity_repaired` adaptation 并打 WARNING (含 message index 与 uid)。这层作为纵深防御, 在主循环未来重构时仍能稳定守住 Anthropic 配对约束。
3. 新增回归测试覆盖三类场景: 同 assistant content 内乱序、跨消息边界 tool_result 早于 tool_use、端到端复现日志故障形态。新增 `TestEnforcePairingSanityPass` 独立测试套件确保兜底分支具备正向回归保护。

**后续防范**

- 任何在多 content block 之间存在**前向引用** (后出现的块定义的标识符被前面的块引用) 的就地改写逻辑, 都必须采用两遍扫描或全局表先建后用, 不可依赖遍历位置上 "上一次循环已经写入" 的隐含次序。
- 纵深防御层 (sanity helper) 必须**独立可单测**, 而不是把 sanity 内嵌在主路径内部 — 否则主路径的快速通道会让 sanity 分支永远走不到正向测试, 缺乏回归保护。
- adaptations 标签 (`pairing_sanity_repaired`) 与主循环标签 (`orphaned_tool_use_repaired`) 分离, 便于运维聚合时按层归因。

**同类问题影响与处理注意事项**

- 历史教训: commit `9061cd0` 曾经实现"两遍扫描 + sanity helper"修复了正是这类问题, 但 commit `2bac9a7` revert 至 v0.3.0 时**连带回滚**了它 — revert 的真实目标是去除 `f497077` / `fdd4a92` / `43488a1` 引入的"zhipu 自清理通道"和"tool_result.id 注入"副作用, 两遍扫描属无辜方。**后续若再次需要 revert `vendor_channels.py`**, 必须先 `grep _enforce_pairing_sanity_pass` 与 `Pass 1` / `Pass 2` 注释, 确认这两段是核心修复而非可以一起回滚的实验性代码。
- 类似 "vendor 私有 ID 跨消息体改写" 场景 (如 doubao、minimax 未来若引入类似机制), 实现时同样应当遵循"先全局收集 id_map、后统一改写"的两阶段模式。
- 单元测试覆盖"块顺序敏感"类 bug 时, 建议在用例命名中显式标注顺序条件 (如 `test_two_pass_handles_inline_tool_result_before_server_tool_use`), 让未来 reviewer 一眼看出测试的边界价值。

---

<a id="I-007"></a>
## I-007：count_tokens 路由 `AttributeError: 'ZhipuVendor' object has no attribute 'name'`

**问题描述**

后台日志反复出现 `POST /v1/messages/count_tokens?beta=true 500 Internal Server Error`，并伴随：

```
File ".../coding/proxy/server/routes.py", line 153, in count_tokens
    channel_fn = get_transition_channel(source, target_vendor.name)
AttributeError: 'ZhipuVendor' object has no attribute 'name'
```

同一时间窗口内大量请求 200 OK、少量请求 500，呈"间歇性"故障特征。

**表因**

`src/coding/proxy/server/routes.py` 的 `count_tokens` 在 153 / 160 两处访问 `target_vendor.name`，触发 `AttributeError` 被 ASGI 中间件捕获返回 500。

**根因**

`BaseVendor` 仅暴露**抽象方法** `get_name() -> str`（`src/coding/proxy/vendors/base.py:75-77`），所有派生类（`AnthropicVendor`、`ZhipuVendor`、`CopilotVendor`、`MinimaxVendor`、`DoubaoVendor`、`KimiVendor` 等）均通过 `_vendor_name` 类属性配合 `get_name()` 返回名称 —— **并无 `name` 实例属性**。该错误访问在 lint/类型检查阶段无告警（因 `BaseVendor` 未在类型系统中约束 `name` 字段），仅在运行时触发。

间歇性原因：第 152 行 `if source:` 是守卫；`source` 由 `infer_source_vendor_from_body(body)`（`src/coding/proxy/convert/vendor_channels.py:357-394`）从请求体启发式推断，仅当出现 zhipu 私有产物（`srvtoolu_*` 形式的 `tool_use.id` 或 `server_tool_use` / `server_tool_use_delta` 类型 content block）时返回 `"zhipu"`，否则 `None`。纯净的首轮 count_tokens 请求 `source is None` 自然绕过 153 行，因此 200/500 共存。

**处理方式**

1. `routes.py:153,160` 将 `target_vendor.name` 改为 `target_vendor.get_name()`，并将结果提取到局部变量 `target_name` 复用，避免重复方法调用与日志/调用点不一致风险。
2. `tests/test_app_routes.py` 新增 `test_count_tokens_triggers_zhipu_to_target_channel`：通过注入 `server_tool_use` + `srvtoolu_*` 让 `infer_source_vendor_from_body` 返回 `"zhipu"`，断言返回 200 且 debug 日志含 `"count_tokens channel zhipu → anthropic"`，证明通道被实际触发。此前 6 个 count_tokens 测试的请求体都是纯净的、未触达该分支，是 bug 长期漏过的根因。

**后续防范**

- 跨模块引用 Vendor 实例字段时，**统一通过 `BaseVendor` 暴露的方法**（`get_name()`、`map_model()` 等），避免直接访问派生类未定义的"假属性"。
- 长期演进可考虑在 `BaseVendor` 增加 `@property name` 指向 `get_name()`，将契约前移到类型系统由 mypy / pyright 拦截 —— 该重构属"演进式设计"范畴，不在本次最小干预范围内。
- 测试覆盖原则：路由层涉及"内容感知"分支（如 `infer_source_vendor_from_body`）时，至少补一个让分支命中的最小用例，避免守卫掩盖代码缺陷。

**同类问题影响与处理注意事项**

- 已 `grep -rn "vendor\.name\b" src/` 全仓扫描，确认 `target_vendor.name | vendor.name` 误用仅 routes.py 的这两处，已随本次修复一并消除。`/v1/messages` 主链路在 executor 中调用 `tier.name`（`Tier` 对象的合法 dataclass 属性），与 vendor 实例 `name` 无关，不受影响。
- 若未来新增 Vendor 子类，仍只需实现 `get_name()` 抽象方法；外部调用方应遵循同一契约，本档案的修复模式可作为参考。

---

<a id="I-008"></a>
## I-008：Gemini embedding 透传至 Vertex AI 上游返回 `request body doesn't contain valid prompts`

**问题描述**

通过本代理调用 Gemini embedding 模型时，上游返回 400：

```
litellm.BadRequestError: GeminiException BadRequestError -
{"error":{"message":"request body doesn't contain valid prompts"}}
POST /api/gemini/v1beta/models/gemini-embedding-001%3AbatchEmbedContents 400
```

litellm 报错日志中 URL 路径是 `:batchEmbedContents`，调用端疑似格式不兼容。

**表因**

litellm 按 Google AI Studio 格式构造请求：
- 路径：`POST {api_base}/v1beta/models/{model}:batchEmbedContents`
- Body：`{"requests": [{"model": "models/...", "content": {"parts": [{"text": "..."}]}}]}`

但实际上游（如 `llms.as-in.io` 这类 Vertex AI 风格网关）只接受 Vertex AI 格式：
- 路径：`POST {api_base}/v1beta1/publishers/google/models/{model}:embedContent`
- Body：`{"content": {"parts": [{"text": "..."}]}}`

且无 `batchEmbedContents` 端点。

**根因**

1. 代理 `NativeProxyHandler.dispatch()` 是字节级透传，对 embedding 端点未做协议适配，直接把 Google AI Studio 格式的 URL/Body 转给 Vertex AI 上游，路由不匹配。
2. litellm `_check_custom_proxy()` 在自定义 `api_base` 场景下会丢失 `v1beta/` 版本前缀，发送 `{api_base}/models/{model}:verb`，使代理原有的 `OperationClassifier` 正则（要求 `v1beta/` 前缀）失配，进而走原始透传分支再次失败。

**处理方式**

1. `src/coding/proxy/native_api/operation.py`：放宽 Gemini 路径正则中的 `v1(?:beta1?)?/` 段为可选，兼容 litellm 丢失版本前缀的异常路径。
2. `src/coding/proxy/native_api/handler.py`：在 `dispatch()` 中新增 Gemini embedding Vertex AI 适配分支：
   - 仅当 `provider == "gemini"`、`operation in {"embedding", "embedding.batch"}`、且 `base_url` 非官方 `generativelanguage.googleapis.com` 时启用；
   - `embedContent` → 重写路径为 `v1beta1/publishers/google/models/{model}:embedContent`，剥离 body 中的 `model` 字段；
   - `batchEmbedContents` → 拆分为多次并发 `embedContent` 调用（`asyncio.gather`），聚合响应为 `{"embeddings": [...]}` 返回；
   - 用量抽取累加各子请求的 `usageMetadata`。
3. `tests/test_native_api_handler.py`：新增 3 个回归测试覆盖单次 / 批量 / 官方上游透传不变三类场景。

**后续防范**

- 协议适配层只对**非官方上游**生效，官方 `generativelanguage.googleapis.com` 仍走字节级透传，避免引入不必要的转换开销与协议偏差。
- 上游路径分支的判定优先用 base_url 域名而非依赖网关行为特征，便于后续扩展（如 Vertex Express、其他 LLM gateway）时的精确匹配。
- 真实链路验证：使用 litellm `embedding(api_base=..., api_key=...)` 单输入 / 多输入分别调用，确认返回 3072 维向量及正确批量计数。

**同类问题影响与处理注意事项**

- litellm 在 Gemini 其他端点（`generateContent` / `countTokens`）同样存在 `_check_custom_proxy` 丢失 `v1beta/` 前缀的 bug；本次仅放宽了 `operation.py` 中的路径正则（让分类器能识别此类异常路径），未对这些端点做格式转换，因为非 embedding 端点的 Google AI Studio / Vertex AI 请求体差异较小，多数上游兼容。如未来出现类似失配再做针对性适配。
- 若上游网关同时支持 OpenAI `/v1/embeddings` 与 Vertex AI 路径，建议优先在客户端配置 OpenAI 兼容路径，减少协议转换链路。

---

<a id="I-009"></a>
## I-009：Dashboard Sessions 页 `Tokens` 列漏算缓存 Token

**问题描述**

Dashboard 的 **Sessions** 标签页中，每条会话的 `Tokens` 列与展开详情卡的 `Tokens` 值，仅统计 `input + output`，遗漏了 `cache_creation`（写缓存）与 `cache_read`（读缓存）。在长链路 Anthropic Prompt Cache 场景下，读取命中常常是 input/output 的数倍，导致 Sessions 页总量被显著低估，与 Overview 标签页（卡片、Token 时序图）跨页口径分裂。

**表因**

前端 `dashboard.py:1597 / 1614` 直接渲染 `s.total_tokens`，该值由 `/api/dashboard/sessions` 透传自 `token_logger.query_recent_sessions()` 的聚合结果。

**根因**

`src/coding/proxy/logging/db.py` 中两条按 `session_key` 分组的聚合 SQL 使用了不完整的求和口径：

```sql
SUM(input_tokens + output_tokens) AS total_tokens   -- 第 607 行（query_recent_sessions）
SUM(input_tokens + output_tokens) AS total_tokens   -- 第 634 行（query_session_profile）
```

而同文件内 `query_usage()`（第 465–466 行分别 `SUM(...)` 四列）与 `query_total_tokens_by_vendor()`（第 584 行 `SUM(input + output + cache_creation + cache_read)`）已采用完整四项口径，构成了同文件内的口径双标。

**处理方式**

复用 `query_total_tokens_by_vendor` 的四项求和表达式，将两处 `total_tokens` 改写为：

```sql
SUM(input_tokens + output_tokens
    + cache_creation_tokens + cache_read_tokens) AS total_tokens
```

不改动 API 返回结构、不新增字段、不改前端 detail-card——前端 `fmtTokens(s.total_tokens)` 调用无须变更。同时在 `tests/test_session_aware.py` 的 `test_query_recent_sessions_basic` / `test_query_session_profile_found` 中追加 `cache_creation_tokens` / `cache_read_tokens` 入参与完整口径断言，覆盖回归。

**后续防范**

- SQL 聚合层涉及"总 Tokens"概念时，必须保持**单一权威定义**（Single Source of Truth）：要么所有视图共用同一求和表达式，要么抽取为常量片段集中引用，杜绝多处独立维护造成的语义漂移。
- 未来若引入新的 token 维度（如 reasoning_tokens、tool_tokens 等），需要全文检索 `SUM(input_tokens + output_tokens` 这一历史模式并同步补齐，避免出现新的口径分裂点。

**同类问题影响与处理注意事项**

- 历次 PR 中 cache token 字段的引入是渐进式的（schema 已有四列、`log()` 入参齐全、Overview 已全口径消费），但部分聚合视图的口径升级被遗漏；任何向 `usage_log` 增列后，**必须**审计所有 `SUM(input_tokens` / `SUM(output_tokens` 出现处的聚合表达式是否需要同步更新。
- 跨标签页同一指标（如"总 Tokens"）的口径一致性，建议在添加新视图时主动与 Overview 现有口径做交叉核对，必要时在 SQL 注释中标注口径来源，便于后续 review。

---

<a id="I-010"></a>
## I-010：Zhipu vendor 间歇性 `[1210][API 调用参数有误]` 拒绝（诊断阶段）

**问题描述**

Zhipu vendor 作为首选 tier 时，处理 `claude-haiku-* → glm-5-turbo` 的部分请求被上游直接拒绝：

```
WARNING Tier zhipu semantic rejection
  (type=invalid_request_error,
   msg=[1210][API 调用参数有误，请检查文档。][...])
  [model=claude-haiku-4-5-20251001, messages=1], trying next tier without recording failure
INFO  Tier anthropic message succeeded (took over from failed tier: zhipu)
```

失败请求统一表现为 `duration<1s + tokens=[0 0 0 0]`，被 zhipu 在入口校验阶段直接拒绝、未消耗任何 token。两次观察窗口失败率分别为 4%（2026-05-23 22:24，glm-4.7 旧映射）与 27%（2026-05-25 17:26+，glm-5-turbo 当前映射），均触发降级至 anthropic / copilot。

**表因**

`is_semantic_rejection` 检测到 zhipu 返回 `invalid_request_error + 1210` 含「API 调用参数有误」中文标记，判定为语义拒绝，跳过下一层 tier。1210 是智谱官方错误码，[官方文档](https://docs.bigmodel.cn/cn/api/api-code) 定义为「参数格式/类型不符规范」（区别于 1213「必需字段缺失」、1214「字段参数非法」）。

**根因（已定位，修复中）**

PR #247 (Step 1 v2) 部署后，2026-05-26 16:30–16:31 的诊断日志显示 8 次连续拒绝**全部携带 `thinking={"type": "adaptive"}`**（Anthropic Claude 4.x 新增的参数类型），而同一时段其他会话的请求持续成功。之前 curl 测试仅验证了 `{"type": "enabled"}`，未覆盖 `adaptive` 类型。GLM 可能不支持此特定类型值，导致 [1210] 参数校验失败。

**处理方式（分阶段）**

- **Step 1（PR #244，已合并）**：在 `executor.py::_build_semantic_rejection_diagnostic` 中输出 thinking / cache_control 相关字段 — 但证据反转，覆盖不足以定位真因。
- **Step 1 v2（PR #247，已合并）**：扩展诊断函数覆盖 `system_kind|blocks(+cc)` / `tools` / `tool_choice` / 采样参数 / `stream` / `metadata_keys` / `content_types` / `body_bytes` 等维度。所有项「仅存在时输出」以控制日志噪声。配套 14 个单元测试（`TestBuildSemanticRejectionDiagnostic`）覆盖各字段组合。
- **Step 2（进行中）**：基于 Step 1 v2 的日志证据，在 `ZhipuVendor._prepare_request` 中实现 **兼容转换**（而非移除）：
  - `thinking.type="adaptive"` → `{"type": "enabled", "budget_tokens": 16000}`（保留 thinking 能力）
  - 新增 `_build_zhipu_request_snapshot` 诊断快照，同时覆盖成功/失败请求，建立可对比证据链
  - 扩展语义拒绝日志的错误体截断限制（200 → 500 字符），保留完整字段级诊断
  - `metadata` 暂不处理（待进一步诊断确认兼容性）

**后续防范**

- **「无证据，不下结论」**：当初版诊断字段无法覆盖根因时，禁止反复猜测，应优先扩展诊断维度抓取更多线索。本次先扩展再修复的迭代节奏可作为同类「黑盒 API 报错」问题的范式。
- **诊断字段设计原则**：所有诊断项应「仅存在时输出」，避免常态化噪声；输出格式紧凑（`key=val`）便于日志检索；参数值用 `!r:.N` 截断防止巨型对象灌入日志。
- **错误码差异化**：智谱 12xx 系列错误码语义并不等价（1210 ≠ 1213 ≠ 1214），未来面对类似 `[code][message]` 形式的供应商错误时，应优先查阅其官方错误码字典，避免基于错误消息字面意思的误判。

**同类问题影响与处理注意事项**

- 其他薄透传 vendor（minimax / kimi / doubao / alibaba / xiaomi）共用 `NativeAnthropicVendor._prepare_request`，若它们也开始报「参数错误」类语义拒绝，可复用本次扩展的诊断函数定位差异。
- 若证据指向 `tools` 字段（如工具 schema 不兼容）、`metadata` 字段（如自定义键被 zhipu 拒收）等具体路径，修复时应优先复用 `convert/vendor_channels.py` 中已有的 `normalize_for_zhipu` / `strip_thinking_blocks` 工具，避免在 vendor 内部重复实现剥离逻辑。
- 部署 Step 1 v2 后，建议观察至少 48 小时收集足够样本（>20 次失败），通过失败/成功请求形态对比统计找出**唯一差异维度**，再进入 Step 2。

---

<a id="I-011"></a>
## I-011：Antigravity 桌面 2.32.1 模型流绕过 `CLOUD_CODE_URL` 通道（前端只见控制面调用次数，无模型/Token 指标）

**问题描述**

v0.6.2 用户报障：Antigravity 经 `CLOUD_CODE_URL=http://127.0.0.1:3392/api/antigravity` 接入后发测试消息，Dashboard Overview / Sessions 只见 Antigravity 调用次数，模型与 Token 指标全空（`unknown` / 0）。

**表因根因**

表因：proxy 落账的 antigravity 行全部为控制面端点（`loadCodeAssist` / `fetchUserInfo` / `fetchAvailableModels` / `cascadeNuxes` 等），零条 `generateContent`；控制面请求无模型与用量语义，`unknown` / 0 属如实记账。根因（上游架构漂移）：桌面 2.32.1 的 Electron 主进程以硬编码常量 `LS_API_SERVER_URL='https://generativelanguage.googleapis.com'` 构造 `--api_server_url` 注入 language_server（`app.asar` 内 `baseLsArgs()`，无 env / settings 覆写点），模型请求以 `/v1beta/models/{model}:generateContent` 直连 Google（lsof 实证 LS 与 Google 443 的活跃直连）；`CLOUD_CODE_URL` 仅被 LS 的 CLIAuthProvider `UpdateEndpointURL` 用于 code-assist 控制面。另证：Orca 托管 `agy_acp_server` runtime（1.4.1）二进制 0 处 `CLOUD_CODE_URL` 引用，模型流走云沙箱 `/v1internal/projects/.../instances/{id}:streamProxyCommand`。调研报告通道③「覆盖默认 agent 全部模型流」基于社区 Windows 旧版逆向样本，对当前版本不成立。

**处理方式**

三层验证排除己方缺陷：① 隔离实例（`CODING_PROXY_HOME` + mock v1internal 上游，真实信封 / SSE 多行 `data:` / CRLF 形态）e2e 实测 model / tokens / session_key 全部落账，`/api/dashboard/{summary,timeline,sessions}` 数据齐全，chrome-devtools 实机渲染 Overview（请求 / Token / 输出 / 图例 `agy | antigravity`）与 Sessions（MODELS / TOKENS / CLIENT）正常；② 生产库取证 antigravity 行全为控制面；③ 二进制 + asar 取证定位模型流硬编码去向。修复 = 文档纠偏（`config-reference.md` §12 覆盖范围、`api-reference.md` §14、`user-guide.md` §4.8、调研报告文首修正块与矩阵③行）+ 指引模型级统计走通道②（agy CLI `GOOGLE_GEMINI_BASE_URL` → `/api/gemini`）。

**后续防范**

对外部逆向结论（尤其未文档化 hook / 私有协议）标注信源版本与时效，接入类文档随客户端大版本升级做真机回归；「指标全空」类报障先分层取证（proxy 落账 → 前端 API → 客户端实际外连），勿先入为主改己方记账代码。

**同类问题影响与处理注意事项**

2.32.1 时模型级用量统计只能走通道②（agy CLI + `GEMINI_API_KEY`），捕获桌面模型流只剩 MITM（自签 CA）或改 `app.asar`（升级即失效），属产品级投入未见授权不做。2026-12-22 按 2.41.1 复核：`language_server` 二进制有 4 处 `CLOUD_CODE_URL` 引用，模型调用改走 v1internal `:streamGenerateContent` 并经 gateway 落账（生产 `usage_log` 自 2026-11-28 起 3166 条 `generate_content`），gateway 与记账链路未改即承接，与上面的预判一致；`app.asar` 仍传 `--api_server_url=https://generativelanguage.googleapis.com`，只看 asar 会误判成模型流不经代理，以生产落账为准。改版边界未确认，文档按 2.41.1 / 2.32.1 分述。

---

<a id="I-012"></a>
## I-012：Dashboard 供应商行拖拽在列表外松开后卡死（行停在半透明，列表不再刷新）

**问题描述**

Overview 页拖动供应商行调整优先级：行越过相邻行（发生一次 DOM 重排）后，指针移到列表外再松开鼠标，被拖行停在半透明（`.dragging`），新顺序不提交；此后状态复位与 10 分钟轮询都不再重绘该列表，刷新页面才恢复。

**表因根因**

表因：`pointerup` / `pointercancel` 只挂在列表容器 `#vendor-list` 上，指针在列表外松开时收尾事件不经过容器，`_tierDragFinish` 不执行，`_tierDrag.active` 永久为真。根因：`pointerdown` 时对被拖行调用 `setPointerCapture`，但拖拽重排会把该行从 DOM 中移走再插回，浏览器随即释放指针捕获（Chromium 实测重排后立刻触发 `lostpointercapture`）；代码注释「捕获后 DOM 重排不丢事件」与实际行为相反。验证覆盖面同样有缺口：#269 的原生 DnD 从未做过浏览器验证，#271 改用 Pointer Events 时的实机验证只覆盖指针在列表内松开的常规路径，未覆盖越过相邻行后在列表外松开。

**处理方式**

`initTierDrag` 加固三处：`pointermove` 每次重排后补一次 `setPointerCapture`；`pointerup` / `pointercancel` 改挂 `document`；`pointerdown` 在已有指针在拖时忽略新的按下（触屏多指不劫持拖拽）。`tests/test_app_routes.py` 补静态守卫（监听挂载点、补捕获位置、重入守卫），`tests/test_dashboard_subscription_card.py` 在最小假 DOM 上执行拖拽状态机（列表外松开 / 多指重入 / 过期缓存补绘 / 失败回滚），逐项做过变异验证（撤掉任一处修复都有用例变红）。对照验证（隔离实例，Playwright 真实指针事件，基线与修复版喂同一份数据）：基线松开后 `_tierDrag.active` 仍为 true 且无 PUT，修复版正常收尾并提交 `PUT /api/tier-order`。

**后续防范**

拖拽与指针捕获类交互必须有浏览器实测：合成事件不触发真实指针捕获，Node vm 测不出。DOM 重排会释放捕获属浏览器既定行为，依赖捕获的交互在重排后要补捕获，收尾监听挂 `document`。验证用例要覆盖指针移出容器后松开、多指重入等边界路径，不能只测常规拖拽。

**同类问题影响与处理注意事项**

同类风险：凡「`setPointerCapture` + 移动捕获元素自身」的实现都会中招（拖拽排序、可拖浮层）。处理时只动监听挂载点与补捕获，不改既有 Pointer Events 状态机（手柄发起、4px 阈值、顺序未变不发 PUT、失败回滚均保持不变）。

---

<a id="I-013"></a>
## I-013：Dashboard 无用量数据时第二次刷新起抛 TypeError（图表空态替换掉 canvas 后未恢复）

**问题描述**

没有用量数据的实例（新装、空库，或所选时间区间内没有请求）上，Overview 首次加载后三张图表显示「暂无数据」；此后每次刷新（手动刷新、10 分钟轮询、切换页签）都在控制台抛 `TypeError: Cannot read properties of null (reading 'getContext')`，右上角显示「刷新失败」。

**表因根因**

表因：`buildVendorDist` / `buildTokenTimeline` / `buildModelTokenTimeline` 在无数据时执行 `ctx.canvas.parentElement.innerHTML = '<div class="empty">…暂无数据</div>'`，空态提示覆盖了 canvas 父节点的内容，canvas 元素随之从 DOM 中移除。根因：空态与图表共用同一个父节点并以内联方式互相覆盖，没有可恢复的状态切换；下一次刷新 `document.getElementById('chart-…')` 返回 null，`.getContext('2d')` 抛错。`refreshOverview` 在构建图表之前已更新 KPI 与状态面板，所以数据其实是最新的，只是报错刺眼、趋势图不再出现。

**处理方式**

新增 `chartContext(id)` 与 `chartEmpty(ctx)`：canvas 恒留在 DOM 中，空态只把 canvas 设为 `display:none` 并在其旁插入提示，下一次构建先移除提示、恢复 canvas 再取上下文。三个构建函数改用这两个入口，并去掉 `buildModelTokenTimeline` 里「canvas 不存在就静默返回」的兜底（它会让图表永远出不来）。新增 `tests/test_dashboard_charts.py`（静态守卫 + Node vm 行为）。真实浏览器对照（无数据实例，同一份 mock 数据）：修复前第二次刷新抛 TypeError、三个 canvas 从 DOM 消失；修复后连续刷新无报错，空态 → 出图 → 空态 → 出图往返正常。

**后续防范**

切换到空态或占位态时，不要用 innerHTML 覆盖承载控件的容器；需要保留的节点（canvas、输入框）只隐藏不移除。带占位态的面板，验证用例至少覆盖一轮「空 → 有 → 空 → 有」往返和连续两次刷新。

**同类问题影响与处理注意事项**

同类风险：任何「无数据时用 innerHTML 替换容器内容」的图表或列表面板（Chart.js、地图、表格容器）；排查时先看报错前的第一次渲染有没有移除节点。Chart.js 实例销毁后再调用 `destroy()` 不会出错（canvas 已置空，直接跳过），空态分支不清空图表变量不影响正确性。

<a id="I-014"></a>
## I-014：Model Bind 下拉缺 GLM 5.4（pricing 与调用记录已有，但内置目录停在 GLM 5.3）

**问题描述**

用户在 Config 页 pricing 给 zhipu 加了 `glm-5.4`，调用记录与 Sessions 页 Models 列也已出现 `glm-5.4`，但 Sessions 页 Model Bind 下拉里没有 GLM 5.4，无法把会话绑到该模型。

**表因根因**

表因：下拉选项来自 `/api/status` 的 `bindable_models`，前端原样渲染、不做过滤。根因：`bindable_models` 在 app 构建时由「内置 vendor 目录（`vendors/model_catalog.py` 的代码常量）∪ `session_policies.bindable_models` 显式条目」合成，pricing 和调用记录都不是目录来源；内置 zhipu 目录停在 GLM 5.3，没有 `glm-5.4`。[session-model-bind.md](../arch/session-model-bind.md) §6 已把「内置目录滞后于上游新模型」列为已知边界，这次是该边界在 GLM 5.4 上的实际触发。

**处理方式**

`_ZHIPU` 补 `("GLM 5.4", "glm-5.4")`；条目随目录自动获得 zhipu 锁定与 identity 映射规则（`glm-5.4 → glm-5.4`，不被 default 回退改写）。`tests/test_model_catalog.py` 补目录与 identity 规则两条回归用例，`tests/test_app_routes.py::test_status_returns_bindable_models` 补 `/api/status` 断言，补完先红后绿。对照验证（隔离实例，Playwright）：`/api/status` 含 GLM 5.4，Sessions 下拉 Zhipu 组首位出现 GLM 5.4，选中后 `PUT /api/session-vendor` 返回 200，绑定为 `vendors=[zhipu]`、`model=glm-5.4`。

**第二步（同日，用户拍板「pricing 并入目录 + 只能下线不能删除」后实施）**：`compose_bindable_catalog` 扩为「内置 ∪ pricing 行（仅 native vendor，配价即入下拉）∪ bindable_models」；pricing 行新增 `online` 字段（false = 下线：不进下拉、PUT 拒绝新绑，executor 锁定链与热切换迁移改用 `get_known_models()` 含下线清单，已绑会话保留）；`ConfigService._plan` 加「pricing 不可缩减」校验（删除/改名/恢复默认丢行一律拒绝，错误只带条数不回显值）；Config 页 Pricing 表去删除、vendor/model 只读、加 Status 列与「下线/上线」，「恢复默认」改「恢复默认价格并保留自定义行」。全量 2270 项通过；隔离实例 + Playwright 端到端：配价即入下拉并可绑定，下线后下拉消失、已绑会话保留并显示 `(off-list)`、新绑 400 指明 offline，删除行被 422 拒绝，`online: true` 恢复可绑。

**后续防范**

上游出新 native 模型（GLM、MiniMax、Kimi、Doubao、MiMo、Qwen）时，配价（pricing 行）即入下拉，无需等发版补目录；非 native 模型或需要自定义 label/tiers 时，Config 页 Session Policies → Bindable Models 加一条 `label` + `model`（`tiers` 留空即可，自动获得 identity 规则），保存并应用配置后生效（每代配置经 `create_app` 重新合成目录）。模型退役走 pricing 行「下线」，不可删除。

**同类问题影响与处理注意事项**

同类风险：所有 native 系 vendor 的新型号。pricing 并入目录已落地（第二步）：配价即入下拉，删除被服务端拦截，退役走 `online: false`；注意该规则使「打错一行 pricing」无法删除只能下线后重加，属刻意取舍。`config.default.yaml` 的默认 pricing 未含 `glm-5.3` / `glm-5.4`，这两个型号的价格需用户按官方公布自配，代码里不臆填。

---

<a id="I-015"></a>
## I-015：Dashboard 编辑 Model Calling 并行度时轮询提交半截输入、每次编辑连发两个 PUT

**问题描述**

在 Overview 的「Model Calling 实时状态」卡片点开某个模型的上限、输入新值时，如果赶上 10 秒一次的轮询，输入框被整体重绘移除；移除触发 blur，挂起的提交把半截输入当成最终值发给 `PUT /api/concurrency`（真实页面复现：想把 10 改成 12，刚敲出「1」时发出了 `{"limit":1}`，成功与失败的闪烁又落在已脱离文档的旧节点上，用户毫无察觉）。另外每次编辑会连发两个相同的 PUT；上限是不可聚焦的 span，键盘用户无法修改；`7.5`、`1e2` 这类输入被 `parseInt` 截断后提交。

**表因根因**

表因：`updateModelCalling` 每轮轮询用 `innerHTML` 整体重建列表，没有判断是否处在编辑态；blur 回调里的 `submit()` 没有幂等守卫，回车提交后移除输入框又触发一次提交。根因：把「每 10 秒刷新」实现成「整块 DOM 替换」，用户正在输入的节点没有被当作受保护的状态；提交路径没有单一出口，「回车提交」与「失焦提交」各自成立、叠加后不收敛。

**处理方式**

Model Calling 改为按 vendor / model 键复用行节点，轮询只改文字与条宽；`_mcEditing` 为真时整卡跳过重绘，输入框、焦点与已输入的内容原样保留。编辑流程重写：上限是可聚焦的按钮；提交带一次性与在途守卫，输入只接受 1 到 20 的整数；请求挂起时 8 秒兜底解除编辑态；结束编辑后焦点回到按钮；成功后就地重算这一行并拉一次状态对齐服务端；结果用静态色标并写入模板里常驻的 `role=status` 节点供读屏播报；编辑一行时点另一行的上限，当前提交完成后接着打开那一行，不再要点第二次。新增 `tests/test_dashboard_overview.py`，在 Node 假 DOM 上覆盖编辑全流程（轮询不打断、回车后失焦不二次提交、非法输入、失败、超时）。真实页面复测：编辑中触发轮询，输入框、值与焦点保留且不发请求；回车后只发 1 个 PUT。

**后续防范**

轮询驱动的面板不要整块重建 DOM，改为按键复用节点、就地更新；用户正在输入的节点视为受保护状态，重绘前先判断编辑态。「失焦即提交」的控件必须有单一提交出口（一次性守卫先落标记再移除节点），验证用例至少覆盖「回车提交后紧跟失焦」「提交未决时再次回车」「输入到一半时刷新到达」三条路径。

**同类问题影响与处理注意事项**

同类风险：其它「变更即提交」的控件，以及任何用 `innerHTML` 周期性重建、内部含输入控件的列表。排查时先问两件事：重绘会不会移除正在编辑的节点；提交函数重入时会不会再发一次请求。用浏览器自动化复现这类时序问题时，要直接调用页面的刷新函数制造「输入到一半时刷新到达」，不要等真实的轮询周期。

---

<a id="I-016"></a>
## I-016：Overview 分布卡图形区下限 250px 高过 3 行订阅卡，订阅卡底部留白 81px

**问题描述**

订阅状态只有 3 行（GLM Coding Plan / Claude Code / Antigravity）时，Overview 并排的两张卡虽然等高，订阅卡底部却有约 81px 空白，环形图在分布卡里上下留出大片空地。视口 1228px 实测：分布卡 329px，订阅卡内容只有 269px，图例折到环下方，环直径 186px。README 首图用 4 行订阅（333px）数据，恰好盖住了这个问题。

**表因根因**

表因：`.dist-card .chart-wrap` 的 `min-height: 250px`，加上分布卡标题（含 16px 下边距）与上下内边距共 79px，分布卡下限是 329px，高于 3 行订阅卡的自然高度 269px，网格默认的 `align-items: stretch` 把订阅卡拉高到 329px。根因：下限按 4 行订阅（333px）的首图数据定，没有拿订阅行数偏少的常见形态校验；等高网格里谁的下限更高，谁就决定整行高度。

**处理方式**

下限改为 180px，图形区的 `flex: 1 1 0` 照旧吃余量：3 行时图形区恰为 190px，两卡同为 269px。4 行（333px）与 8 行（589px）时与改前逐像素一致（hero / worst 数据集整页截图逐字节相同），堆叠档（1179px 及以下）不受影响。订阅行数 4 到 3 再回 4 时，分布卡 333 到 269 再回 333，随行数回缩。截图同构数据在 1228px 下环直径 186 缩到 126px。`tests/test_dashboard_overview.py` 钉住下限不超过 190px。

**后续防范**

等高网格里的保底高度，要小于最矮常见形态的内容高度；验证两栏等高要用 3 行订阅的数据（用户实机的常见形态），不能只看 README 首图的 4 行。

**同类问题影响与处理注意事项**

订阅行只有 1 到 2 行（空数据）时，订阅卡仍会被 180px 下限拉高留白，属等高网格的固有表现，不再继续降下限（环会小到难以辨认）。供应商 6 个以上且视口窄于 1300px 时图例折成 3 行，环直径约 99px，仍可辨认。其它「随邻卡等高 + min-height」的组合改动时，同样先算邻卡最矮形态的内容高度。

---

<a id="I-017"></a>
## I-017：Antigravity 透传会话在 Sessions 页 Title 列恒为「–」（gateway 只旁路记账、从不写标题，改为从首个 user 回合的 `<USER_REQUEST>` 内文成题）

**问题描述**

Sessions 页的 Title 列与展开详情对 Antigravity 会话恒显示「–」（任务 Issue #330）。以点名的会话为例：42 条 `generate_content` 请求、`session_key` 正常落账，`session_meta` 里却没有它的行。`usage.db` 只读核对：antigravity 会话 4 个、有标题 0 个；同期 cc 会话 13582 个、有标题 11835 个。

**表因根因**

表因：`session_meta.title` 的唯一写者是路由链的 `_RouteExecutor._maybe_write_session_title`，`AntigravityGatewayHandler.dispatch` 只用 `parse_request_envelope` 旁路取 model 与 session_key 记账，gateway 侧对 `set_session_title` 零调用。根因：新增客户端通道时没有对照「会话 key、标题、Sessions 视图」三件套逐项核对，标题是 CC 路由链路的既有能力，透传通道只接了会话 key。

**处理方式**

信封解析带出首个 user 回合的文本 part（`RequestEnvelope.user_texts`）；新增 `antigravity_gateway/title.py`，只认以 `<USER_REQUEST>` 开头且闭合的壳内文本，候选交给与 cc 链路同一个 `_derive_title_from_user_texts`（600 字上限、空白折叠、`title_exempt_prefixes` 豁免）；未闭合、空壳、未知 XML 块、裸文本一律不成题，只留 DEBUG 原因码。写入放在响应后的记账路径（`_record_usage` 与 `_record_failure`），数据库争用不拖慢转发；写失败只记 WARNING（异常类型名与会话 key 前 12 位）。`title_exempt_prefixes` 经 `create_app` 注入 gateway handler，`title_vendor_bindings` 不接入（透传会话没有路由可绑）。用例见 `tests/test_antigravity_gateway.py`。

**后续防范**

新增客户端通道时对照三件套清单：会话 key 落账、会话标题写入、Sessions 页列渲染（含非 cc 形态 key 的解析）。标题是「首写胜出、没有修改入口」的数据，准入规则宁可 fail-closed：没有 wire 样本的形态先只记原因码，拿到证据再扩规则。

**同类问题影响与处理注意事项**

标题取的是首条用户请求原文（本机首回合中位数约 211 字符），不是摘要，152px 列宽下靠悬停看全文。拿不到标题的形态：sub-agent 轨迹（无壳）、上下文压缩后才被 proxy 看到的长会话（首条 user 文本以 `<COMPACTED_HISTORY>` 开头）、首回合只有图片；这些靠 DEBUG 原因码取证后再扩规则（#329）。升级前已存在的未压缩会话续聊一轮即自动补写。`scripts/backfill_session_titles.py` 默认只读 CC 转录；`--only-dirty` 模式另读 Orca 托管的 Antigravity 转录（见 [I-028](#I-028)）。客户端自带的会话标题（`Conversation ID: <uuid>, Title: <title>`）只采证不采用（#326）。gateway 对 executor 私有函数的依赖待抽模块解除（#328）；Sessions 页对非 cc 会话的渲染缺陷见 #327。

**复盘（2026-12-05，#326 ~ #330 收口）**

- 派生 Issue 的处置：#328 纯文本推导抽成 [`routing/session_title.py`](../../src/coding/proxy/routing/session_title.py)（gateway 只依赖它）；#329 用客户端二进制静态取证 + 本机 transcripts 实测扩规则——压缩块内 `<INITIAL_USER_REQUEST>`（`buildCompactedHistory` 模板确认存在）内文是壳时成题，sub-agent 派发消息模板（`The following is a <SYSTEM_MESSAGE>…` + `[Message] timestamp=… sender=<uuid> priority=… content=`）精确命中时任务正文成题，并收紧三处会出垃圾标题的形态（壳内压缩块 / 裸文本在前再接壳 / 同 part 两个壳）；#326 证伪关闭：`Conversation ID: %s, Title: %s` 只被 `conversationDetailsFromScopeItem`（描述**被引用的其它会话**）引用，自我标识行恒为无 Title 形态，`client_title` 采证移除，会话身份只认无 `Title` 后缀的行；#327 Sessions 页按客户端类别渲染第二行、透传会话 Model Bind 占位 + 后端 422；#330 修复已随 v0.6.14+ 发布，正式代理 v0.6.17 自升级以来只有控制面调用（listExperiments / fetchAvailableModels），`generate_content` 零样本，新会话点亮待用户下次使用 Antigravity 时按 I-017 回访清单核对（DEBUG 行现带 `request_type`）。
- 教训：「线索」不等于「证据」——二进制里的格式串属于哪条代码路径，用 pclntab 函数名表定位引用点（ADRP+ADD 扫描）才能判断它是否在 wire 的自我标识行上；同理客户端本地 transcripts 是 cheapest 的 wire 形态样本，比等真机流量快一个量级。

---

<a id="I-018"></a>
## I-018：Model Bind 绑定会话在绑定模型的 vendor 故障时不回退（429 直接透出、熔断时 400）；改为归属 vendor 优先、按订阅状态顺序回退到其他 vendor 的同档模型

**问题描述**

用户给 Sessions 页的某个会话设了 Model Bind（如 GLM-5.4）后，该模型的调用出现 429、529、额度用光时，代理不像 Default 那样从订阅状态里的 vendor 优先级找下一个可用 vendor，而是把错误直接返回给客户端。期望的行为是按订阅状态顺序回退到其他 vendor 的同级别模型（GLM-5.4 对应 Opus，GLM-5.3-Flash 对应 Sonnet，以此类推）。

**表因根因**

表因：mock 复现同一 zhipu 故障，Default 由 anthropic 接单返回 200，Model Bind=glm-5.4 在 429 时直接返回 429（anthropic 从未被调用），在 zhipu 断路器 OPEN 时返回 400「绑定模型 glm-5.4 的锁定 vendor 链无可用层级」。根因：PR #291 为「绑定模型只发给原生支持它的 vendor、不做跨系列静默降级」设计了严格链，`_resolve_effective_tiers` 对带归属 tiers 的目录条目只返回归属 vendor、不尾部追加，它就是最后一层，任何错误都没有下一层可换；`_try_gate_tier` 的模型门控又会把不认识绑定模型的 vendor 整个跳过，即便放开链路也无法回退。当时的取舍是「可用性换确定性」，与这次的使用预期相反。

**处理方式**

链路改为「链头 + 订阅顺序尾部」：链头取 `policy.tiers`（空则取目录条目的归属 vendor），其后接其余 tier，顺序即订阅状态（Overview 拖拽）的当前顺序；触发条件、熔断、限速、cap error、health check 全部复用现有 failover 机制，绑定本身不改写，归属 vendor 恢复后下一请求自动回到它。模型门控下线，改为逐 tier 计算请求模型（`routing/model_level.py`）：vendor 认识绑定模型发原名，否则按绑定档位（opus / sonnet / haiku）换算为该档位的 Claude 名，由对方 vendor 自己的 `model_mapping` 落到同档模型。档位由现有 `model_mapping` 反查（规范名与客户端模型名作探针，只认 exact / pattern 命中，default 回退不算证据），不新增配置面；查不到档位时回退 tier 收到客户端原模型，等同 Default。逐 tier 规则分三类：链头认识绑定模型发原名、不认识跳过；链头之后的回退 tier 档位已知则认识发原名、不认识发规范名，档位未知发客户端原模型；无归属的自定义条目只让认识该模型的 tier 接单。executor 对每个 tier 派生 `tier_body`（shadow copy），用量落账、漂移告警、failover 日志的「→ next」均改用实际值（此前「→ next」按全局顺序索引，绑定重排后会报错下一个 vendor）；回退接单记 INFO。新增 `tests/test_model_level.py`、`TestModelBindFailover` 与用真实 vendor 类和默认映射的 `TestModelBindFailoverRealVendors`，改写 `test_model_catalog.py` 中固化严格链的 5 个用例；独立复审抓出的 4 个问题（自定义条目首个 tier 被静默换成 claude 名、错误自定义名漏给健康 vendor 累计其熔断、链头熔断时回退无日志、Copilot 回退误报漂移）已修并各有回归；隔离实例（mock 上游，映射按用户示例）13 项 e2e 通过，覆盖 429 / 529 / 流式 / 熔断跳过 / 恢复回切 / 全链失败 / 反向回退 / Default 对照。

**后续防范**

改动路由链路语义时，先在 [session-model-bind.md](../arch/session-model-bind.md) §2 与 §6 查该语义是否来自上一轮的显式取舍，取舍反转要同步改文档、注释和固化旧语义的测试。回退行为用「同一故障下 Default 与 Bind 对照」的 mock 复现来验，不只看单边结果。`LEVEL_CANONICAL` 是内置目录的子集，由测试钉住，发版换主推型号时同步更新。涉及 vendor 能力判定（`supports_model`）的路由改动，测试必须用真实 vendor 类而不是 mock：mock 的判定掩盖了「未知名被宽容放行」这类真实 vendor 的行为差异。

**同类问题影响与处理注意事项**

GLM 故障时流量会落到 Claude 订阅，成本与额度外溢是预期行为，靠 INFO 日志与 Sessions 页 Models / Vendors 列观察。CC 的辅助调用（如 haiku 标题探测）同样被改写为绑定模型，回退时随绑定档位走。anthropic→zhipu 方向没有 `VENDOR_TRANSITIONS` 通道（存量问题）：回退后再回 zhipu，历史里的 thinking signature 可能被上游 400，随后落回 anthropic，多一次往返。需要「只用该模型、宁可报错」的严格绑定时，目前没有开关（YAGNI，待有明确需求再加）。默认配置下 zhipu 的 opus 档指向 `glm-5.2`，GLM-5.4 要对应 Opus 必须先在 `model_mapping` 里把该档目标改为 `glm-5.4`，否则档位查不到，回退 tier 收到客户端原模型。

---

---

<a id="I-019"></a>
## I-019：启动自动登录只读 legacy flat 字段，vendors 列表格式下永不触发；托管启动（非 TTY）不再弹浏览器 OAuth

**问题描述**

`coding-proxy start` 的自动登录（`cli/auth_commands.py::auto_login_if_needed`）只看 `cfg.copilot.enabled` / `cfg.antigravity.enabled`，YAML → Dashboard Config 迁移后配置以 `vendors[]` 列表为准，legacy 字段恒为默认值（enabled=False），启动自动登录从不触发（#282）。另外托管启动（systemd / launchd / 容器，stdin 非 TTY）没有人能完成浏览器授权，GitHub device flow 轮询最长会阻塞启动 5 分钟。

**表因根因**

表因：迁移期为了「零行为变化门禁」保留了读 legacy 字段的旧路径，follow-up 没有跟上。根因：同一语义（启用的 OAuth vendor）有两个读取口径（legacy 字段 / vendors 列表），没有以 schema 校验器迁移后的 `vendors` 为单一事实源；登录流程默认假设「本机有人在看浏览器」。

**处理方式**

`_enabled_vendor(cfg, type)` 按 `vendors[]` 中启用且未显式配置密钥字段（`github_token` / `refresh_token`）的条目判定，client_id / secret 优先取 vendor 条目、回退 `auth` 段；legacy YAML 经校验器迁入 vendors，两种格式同一口径。`auto_login_if_needed(..., interactive=True)`：`start` 传 `interactive=sys.stdin.isatty()`，非 TTY 整体跳过（不构造 provider、不读写 store）。用例见 `tests/test_auto_login.py`。

**后续防范**

新增 vendor 级能力时只从 `ProxyConfig.vendors` 读，不要再碰 legacy flat 字段；任何会等待人交互的启动路径都要有「无人值守」退路。

---

<a id="I-020"></a>
## I-020：Google reauth 回调等待在事件循环内同步阻塞（POST /api/reauth/google 可致整个代理卡死）

**问题描述**

`GoogleOAuthProvider.login` 用 stdlib `HTTPServer.handle_request()` 在 `async` handler 里同步等回调（最多 2 分钟 × 120 次），`POST /api/reauth/google` 一次请求即可让整个代理的事件循环挂起——期间所有转发、Dashboard、健康检查都停摆（#283）。同时授权链接只打印在服务进程所在主机的终端 / 浏览器，远程触发 reauth 的人看不到要做什么。

**表因根因**

表因：把为 CLI 写的同步登录流程原样接进了 async 协调器。根因：登录流程没有把「等待用户」与「等待回调」分开——前者需要把引导信息回传给触发方，后者必须异步且有超时。

**处理方式**

回调等待改为 `asyncio.start_server`（loopback 随机端口）+ `asyncio.wait_for(done.wait(), timeout)`，请求读取带 `_MAX_REQUEST_BYTES` / `_MAX_REQUEST_SECONDS` 上限，不再阻塞其他协程；state 校验、`error` 参数、超时语义不变。provider 的 `login(on_prompt=..., open_browser=...)` 在打开浏览器前回传 `LoginPrompt`（Google：授权链接；GitHub：验证页 + 设备码），`RuntimeReauthCoordinator.get_status()` 进行中带 `prompt`，`GET /api/reauth/status` 原样返回；`coding-proxy auth reauth` 轮询状态并打印链接 / 代码直至成功或失败（`--wait`）；Overview 的 copilot / antigravity 行加「🔑 登录」入口与「等待授权」胶囊（事件委托 `data-reauth`，不写内联 onclick）。用例见 `tests/test_google_login.py`、`tests/test_runtime_reauth.py`、`tests/test_dashboard_subscription_card.py::test_reauth_badge_states_and_delegated_click`。

**后续防范**

async 路径里出现任何 `handle_request()` / `time.sleep()` / 阻塞 socket 调用一律视为缺陷；交互式流程一律提供 `on_prompt` 回传，不要依赖进程所在主机的终端或浏览器。

---

<a id="I-021"></a>
## I-021：tokens.json 非原子写且 CLI 与 server 持有过期快照互相覆盖

**问题描述**

`TokenStoreManager.save()` 先按 umask 建文件再 `chmod 0600`（存在宽权限窗口），且 server 在 `create_app` 时 `load()` 一次后不再重读：CLI `auth login` 写入的新 token 会被 server 后续 reauth 写回的旧快照覆盖（#284）。

**表因根因**

表因：`set()` 把整份内存快照写盘。根因：文件有两个写入方（CLI 进程 / server 进程），内存快照被当作事实源。

**处理方式**

`set` / `remove` 先 `_read_disk()` 再只改本 provider（其他 provider 以磁盘最新值为准，磁盘上已被登出的 provider 不写回），落盘复用 `config/home.write_private_atomic`（同目录 0600 临时文件 + `os.replace`，失败清理临时文件）。用例见 `tests/test_auto_login.py`（合并、删除、0600 + 原子替换）。

**后续防范**

多进程共享的文件一律「写前重读 + 单键修改 + 原子替换」；后续若把 tokens.json 并入 config.db 的 secret 表，沿用同一 vault 机制即可。

---

<a id="I-022"></a>
## I-022：Overview 拖拽排序 / 并行度内联编辑仅内存态，重启即丢

**问题描述**

`/api/tier-order` 拖拽、`/api/concurrency` 内联编辑只改内存，Config 页 Tiers 只能靠「使用运行中顺序」按钮手工对齐（#285）。

**表因根因**

表因：两个入口诞生于 config.db 之前。根因：运行时调整与配置存储没有写穿关系，两个事实源靠人同步。

**处理方式**

新增 `server/runtime_config.py`：`persist_tier_order` / `persist_concurrency` 用 `ConfigService.apply_changes` 把值写进 `tiers` / `vendors.<type>.concurrency.models`，**不走** `PUT /api/config` 的 preflight → activate（热切换会重置熔断 / 限流 / 配额运行态，违背拖拽排序「保留当日用量」的契约）；写后把 revision 记入 `running_revisions`、运行中的 `ProxyConfig.tiers` 对齐存储物化值（Config 页无「尚未生效」提示，无实质变化的保存被 `_up_to_date` 识别不换代）。顺序：先校验（与 `router.reorder_tiers` 同款）→ 远程 `token` 模式校验 admin → 写穿 → 运行时重排；不可写部署（legacy 只读 / config.db 未初始化）退回只改内存，响应 `persisted=false` + `persist_error`，前端控制台提示。`POST /api/reset` 带 vendors 同样写穿。用例见 `tests/test_runtime_write_through.py`。

**后续防范**

新增运行时调整入口时先问「重启后要不要保留」：要就写穿且不换代（本模式），不要就明说只改内存。

---

<a id="I-023"></a>
## I-023：配置连续误操作无法回滚；config.db schema v2 新增 config_history

**问题描述**

config.db 只有最新态 + per-section Reset，连续误操作无法回到任意历史版本（#286）。

**表因根因**

表因：没有变更历史。根因：存储层只有「当前覆盖」一个时间维度。

**处理方式**

`config.db` schema v1 → v2：新增 `config_history(id, at, actor, sections, secret_paths, snapshot)`，`StoreTxn.record_history` 与业务写入同事务（写入失败历史也不落），超过 `MAX_HISTORY=50` 在同一事务裁掉最旧行；快照只含 `config_section` 的非密钥覆盖值，密钥只记路径（`data 内只含 SecretRef 引用不含密文`）。`ConfigService.history / history_entry / rollback_payload`：`mode=after`（回到该条目之后的配置）/ `mode=before`（撤销该条目——更旧一条的快照，没有则恢复默认），只还原可编辑 section，当前有覆盖而目标没有的 section 一并 reset，bootstrap 与密钥不回滚。HTTP：`GET /api/config/history`、`GET /api/config/history/{id}?mode=`（当前 → 目标差异）、`POST /api/config/history/{id}/rollback[?mode=]`（与 PUT 同一提交 + 热切换链路，actor 记 `rollback:<mode>#<id>`）；Config → System › History 页签。旧 v1 文件首次写入时自动建表。用例见 `tests/test_config_history.py`。

**后续防范**

命名上刻意用 `history` 而非 issue 建议的 `config_revisions`：`revision` 在本仓库已是 per-section 乐观并发计数器，复用会混淆。

---

<a id="I-024"></a>
## I-024：非 loopback 部署的管理面只有本地 admin token；server.remote_admin 按远程判定管控

**问题描述**

admin token 只保护 `/api/config*`，前提是 loopback 部署；`host=0.0.0.0` + 反向代理时 `/api/status`、`/api/reset`、`/api/tier-order` 等管理面对远程完全敞开（#287）。

**表因根因**

表因：I-001 的 admin token 只覆盖配置写接口。根因：安全模型没有「远程」这一维度——L1 跨站、L2 Host 白名单解决的是浏览器侧威胁，不是「谁能从网络上管理我」。

**处理方式**

`security.py` 新增 L3：`is_remote_request` = 请求 Host 或连接对端 IP 任一不是 loopback / 本机 IP（同机反代：Host 公网名 + 对端 127.0.0.1 仍判远程；本机经 LAN IP 直连算本机；反代改写 Host 为 loopback 的部署无法区分，文档要求保留原始 Host）。`server.remote_admin`（bootstrap，CLI 改后重启）：`deny`（默认）管理面远程一律 403，只暴露代理接口；`token` 远程非透传 `/api/*` 须带有效 `X-Coding-Proxy-Admin`，Dashboard 页面 / 静态资源照常可达，前端统一 `apiFetch` 附带 `#admin=` 片段带入的 token（与 Config 页共用 localStorage 键）。本机访问行为不变。启动横幅对非 loopback 主机名提示远程策略。用例见 `tests/test_security_middleware.py`（L3 五例）、`tests/test_generations_cli.py`。

**后续防范**

新增管理面路径默认落在 `requires_host_check` 范围内即自动受 L3 约束；不要为了方便给某条 `/api/*` 开「免 token」口子。

---

<a id="I-025"></a>
## I-025：发布手册仍按已删除的 promote.yml 编写，另有 4 处断链 / 断锚

**问题描述**

`docs/ops/ci-cd.md` 通篇按「release.yml + promote.yml 双流水线」描述，而 `promote.yml` 已删除；按其「创建 Release 时不标记 prerelease 以直达生产 PyPI」操作会得到一个不发布任何产物的 Release（#311）。另有 `framework.md` / `design-patterns.md` / `routing.md` / `testing.md` 四处断链。

**表因根因**

表因：流水线重构后手册没有跟上。根因：文档没有随 YAML 变更的校验手段（链接与流程都靠人记）。

**处理方式**

按现行 `release.yml` 重写手册（三阶段：build 矩阵 → TestPyPI 无审批 → `pypi` environment 人工审批后自动提升为 stable / Latest 并发布； prerelease 是前提、热修复同路径、wait timer 调整而非绕过）；修 4 处断链（pricing 路径、`design-patterns.md#composite` 与 `vendors.md#vendor-classification` 补显式锚点、不存在的 `test_usage_recorder.py` 并入 `test_router_executor.py` 行）。全仓 Markdown 相对链接 + 锚点脚本核对 0 断链。

**后续防范**

改 `.github/workflows/*` 时同步核对 `docs/ops/ci-cd.md`；提交前跑一遍链接 / 锚点核对脚本。

---

<a id="I-026"></a>
## I-026：订阅状态面板 Claude 被动采集真机回访（#300）

**问题描述**

Overview「订阅状态」卡片的 Claude Code 行走 unified ratelimit 响应头被动采集，需正式代理承载真实 CC 订阅流量后点亮（#300）。

**回访结论（2026-12-05，正式代理 v0.6.17）**

- 三家行齐全；GLM 行真实数据（Max 档：5h 48%、周 27%）；Antigravity 行真实数据（Gemini weekly / Claude+GPT 窗口，含 exhausted 标记），无 #304 的「未启用」回归；
- Claude 行自 15:52 重启以来无 anthropic 订阅流量（usage_log 核对），正确显示「等待首个请求（被动采集）」；v0.6.3 已实测点亮，此后 `subscription_status.py` 只有窗口字段与 Antigravity 回退两处改动，被动链路未变；
- Claude 档位展示需服务端接管 OAuth（B 路线），本期未实施，见 [subscription-status.md](../arch/subscription-status.md)「已知边界」。

**后续防范**

被动采集类指标的真机验证要在「重启后且有真实流量」的窗口内做，否则只能验证到空态。

---

<a id="I-027"></a>
## I-027：合盖睡眠后熔断迟迟不到期；熔断 / 限速 / 配额 / token 过期改用计入睡眠的时钟

**问题描述**

2026-12-17 合盖期间，CC 会话在 08:37 的一次 DarkWake 里发出 `/compact`，此时 DNS 不通，zhipu、anthropic 两层先后熔断（zhipu 退避到 1920s，anthropic 300s）。10:05 开盖时墙钟已过去 92 分钟，10:09 发「继续」仍收到 400「无可用供应商层级」，手动 `POST /api/reset` 后才恢复。

**表因根因**

表因：anthropic 熔断器按 300s 倒计时，开盖时只走了约 260s（几次 DarkWake 加开盖后 4 分钟）。根因：熔断恢复、限速截止、配额窗口与 token 过期都用 `time.monotonic()` 计时，它在 macOS 上是 `mach_absolute_time()`，在 Linux 上是 `CLOCK_MONOTONIC`，都不计系统睡眠时间，合盖多久就少算多久。

**处理方式**

新增 [`clock.py`](../../src/coding/proxy/clock.py)：`clock.monotonic()` 在 macOS 读 `CLOCK_MONOTONIC`（clock_gettime(3) 写明睡眠期间继续递增），在 Linux 读 `CLOCK_BOOTTIME`（含 suspend），其他平台或 clock 不可用时退回 `time.monotonic()`。`circuit_breaker`、`tier`、`rate_limit`、`quota_guard`、`token_manager` 共 18 处改用它，[routing.md](../arch/routing.md) 补了计时口径。本机开机后 pmset 只记录到一次约 24s 的合盖睡眠，两个时钟相差 16.6s。

验证：新增 `tests/test_clock.py`（平台选钟，外加 macOS / Linux 真机断言）和两条睡眠回归用例（熔断、token）；把实现临时换回 `time.monotonic()` 后两条回归用例都失败。另有 13 条旧测试拿 `time.monotonic()` 当基准，在 macOS 上差出 16.6s 而失败，已统一改用 `clock.monotonic()`。全量 2525 passed。真机合盖回归没做，需要人工合盖 5 分钟以上再发请求。

**后续防范**

- 存下来再拿来比较的时间戳，产生和比较必须用同一个时钟：熔断、限速、配额、过期类计时一律用 `clock.monotonic()`，测试也以它为基准，patch 目标是 `coding.proxy.clock.monotonic`；
- 只量"运行了多久"的耗时（请求 duration、CLI 等待）继续用 `time.monotonic()`。

**同类问题影响与处理注意事项**

- 修复随下一个版本发布（当时生产代理为 PyPI 0.6.24），升级重启前合盖仍会复现，临时办法是开盖后在 Dashboard 点「状态复位」（`POST /api/reset`）；
- 所有层级都失败或被跳过时（如睡眠中断网的 ConnectError），请求不写 usage_log，Dashboard 上看不到，本次未处理；
- 同日会话从 Sessions 页消失是另一个原因：Orca 在开机后过早拉起 CC，进程环境缺 `~/.zshrc` 里的 `ANTHROPIC_BASE_URL`，直连了官方 API（transcript 的 `api-request-route.provider` 为 `anthropic`，回复带 `req_` id）。已在 `~/.claude/settings.json` 的 `env` 兜底，与代理代码无关；
- `subscription_status`、`subscription_signals`、`auth/runtime`、`concurrency` 仍用 `time.monotonic()`：都是缓存 TTL、活动信号、"多久前"展示与 10s 峰值窗口，睡眠后最多显示一段旧数据，不影响路由；
- Windows 仍走 `time.monotonic()`，是否计入睡眠没测。

---

<a id="I-028"></a>
## I-028：Sessions 页标题被 Orca 注入模板占位；推导器加 Orca 拆包，历史 39 条按转录回填

**问题描述**

Antigravity 会话 `23a44a12-…` 的标题是 `[Conversation context carried over from an earlier agent in this chat…]` 开头的整段模板。同页还有 7 类同源问题：Orca 派发 worker（`You are working inside Orca… === TASK ===`）、分支命名载荷里的派发模板、跨 Agent 交接（`Continue work from the prior Orca session…`）、后台记忆整理（`Tidy-up: tidy your memory…`）、PI 调用 Skill（`<skill name="pr-feature">` 整份 SKILL.md）、`<browser_instruction>` 与 `<local-command-caveat>` 噪声块。

**表因根因**

表因：这些模板都是首条 user 文本，Antigravity 的还包在 `<USER_REQUEST>` 壳里，推导器按真实输入成题。根因：Orca 新增的注入形态没有进入 [`routing/session_title.py`](../../src/coding/proxy/routing/session_title.py) 的识别表；通用 `^you are` 家族找不到分隔符时按真实输入放行，派发模板正好落进这个口子。

**处理方式**

`unwrap_orca_envelope` 在清洗前拆包，CC / PI / Antigravity 三条链路共用：续接取 `[End of prior conversation context…]` 之后的新消息，没有结束标记时取最后一个 `[user]` 段，新消息是 Agent 邮件时取最后一个 `Subject:`；`[Orca: …]` 旁注及其后的 `<<< … >>>` 数据块剥除。派发取 `=== TASK ===` 段并去掉 `# 任务：` 标题前缀；交接成题 `[续接] <原会话名>`；记忆整理成题 `[记忆整理] Orca 后台记忆整理` 并归入辅助标签。分支命名 / 会话命名的载荷也过一遍拆包。PI Skill 调用合成 `/名称 参数`，两个噪声标签进白名单。23a44a12 现在的标题是 `逆地理图核对：一致，未重生成`。

历史回填：[`scripts/backfill_session_titles.py`](../../scripts/backfill_session_titles.py) 新增 `--only-dirty`，只处理「存量标题按现行规则重推不等于自身（忽略空白差异）」的行，依次用 CC 转录、Orca 的 Antigravity 转录（优先未截断的 `transcript_full.jsonl`）、PI 转录、存量标题本身重推。生产库 15,809 行中 39 条回写，26 条推不出保持原样（早期 `<ide_opened_file>` / caveat 标题、截断后已无关键段的 Orca 模板），备份为 `usage.db.backup-20261221T093534Z`。01a27fbf 的标题是用户引用旧 bug 文本的真实输入，用 `--protect-prefix` 排除。新增 `tests/test_session_title_orca.py` 等 29 条用例，全量 2554 passed。

**后续防范**

- 新的 harness 注入形态先拿转录原文取证，再加锚定在消息开头的规则，并配「手打同类文本不被误判」的反例；
- Antigravity 的 `transcript.jsonl` 会截断中段（`<truncated N bytes>`），取证与回填用 `transcript_full.jsonl`，它与 wire 一致。

**同类问题影响与处理注意事项**

- 规则随下一个版本发布才进生产；发布前 Tidy-up 会话虽已回填为 `[记忆整理] …`，在旧进程下仍不会标成「辅助」；
- 续接会话没有用户新消息时，标题取自 Agent 邮件主题，不是用户本人输入；
- `[会话命名]` / `[记忆压缩]` 存量标题在 160 字截断前没有 `Session:` 行，推不出交接名，保持原样。

<a id="I-029"></a>
## I-029：全仓审计复现的 11 个缺陷：并发串模型、流式中途换家、缓存重复计数、坏值与异常响应体

**问题描述**

1. 并发时 Antigravity 把 opus 请求发给 haiku（账也记错），Copilot 重试与报错串模型；
2. 流式播到一半上游断开就换下一家，客户端收到两个 `message_start`；
3. OpenAI / Gemini 的缓存 token 在输入与缓存读里各记一遍；
4. 流式 400 错误体没有 `message` 时抛异常，不试下一家；
5. 非流式成功不清零失败次数，500 与 200 交替也会熔断；
6. 模型并行度填 0 能保存，请求永远排队；
7. 日志级别写小写能保存，启动装日志时抛错；
8. 429 空响应体冷却 0 秒；
9. 后面的层熔断时，客户端只看到「无可用供应商」；
10. YAML 顶层字段留空，读配置抛错；
11. 管理接口请求体形状不对回 500。

**表因根因**

`await` 之后读实例上的 `_last_*` 诊断字段当请求状态（1）；上游 JSON、请求体与 YAML 按理想形状处理，null 直接切片、`.lower()` 或解包（4、8、10、11）；流式与非流式各写一遍规则，一边漏记成功或异常，流式也没判断「是否已发出数据」（2、5、9）；没区分各家「输入总数」是否含缓存（3）；写入边界缺校验，存量坏值无兜底（6、7）。

**处理方式**

- 流式一旦发出数据，该层按末层处理：记熔断并抛出，由路由层发 `event: error`；
- 缓存扣减收敛到 `uncached_input_tokens`；流式按「总数减已知缓存」逐帧重算，净值 0 也写得进去；Anthropic 口径不减；只有 `prompt_tokens` 时（供应商基类非流式、`message_start`）同样扣减；
- 上游把整个用量对象或缓存数写成 `null` 时按空处理，不再抛错换家（流式中间帧带 `"usage": null` 见 I-005）；
- 并行度与日志级别保存时拒绝坏值；存量并行度小于 1 按 `default`，日志级别按 `INFO`；
- 其余按最小改动修根因；改到旧数的 9 条测试随口径更新。

**后续防范**

- 请求相关的值只经局部变量或返回值传递，`_last_*` 只给诊断接口读；
- 上游与存量数据先归一类型再做字符串操作；
- 改路由规则时流式、非流式两条路径一起测；
- 改用量口径前，先在 `src` 搜出每一处读 `prompt_tokens`、`cache_read_input_tokens` 和整个 `usage` 的地方，流式、非流式逐个对：只按问题清单点名处改会漏。

**同类问题影响与处理注意事项**

- 历史用量里多算的缓存数不回填；
- 仍未改：Gemini 响应转 Anthropic 丢缓存数；`/v1/messages` 与 `count_tokens` 收到坏请求体回 500；流式 400 且响应体为空算首家失败；`_compat_trace` 挂在供应商对象上，并发会串 trace；
- 上游 SSE 在一行中间断开时，追加的 `event: error` 会接在半行后面。

<a id="I-030"></a>
## I-030：两批没用或重复的代码清减；包入口不再转发子模块里的名字

**问题描述**

全仓审计（基线 v0.6.28）查出没有调用方的函数和字段、`Backend*` 与下划线旧名字、`vendors/copilot_urls.py` 垫片，以及多个包 `__init__.py` 里无人经过的转发。

**表因根因**

重命名和合并模块时留下别名与转发，之后没有清点引用；包入口按对外门面写了转发，仓内代码却直接导入子模块。

**处理方式**

分两批删除，[vendors.md](../arch/vendors.md) §7 写明 v2 才移除的 10 个旧名字保留。`copilot_urls` 垫片和四个下划线旧名字删之前有调用方，它们已改从 `vendors/copilot_models.py` 导入。HTTP 路由、CLI 参数、配置键由 `tests/test_interface_snapshot.py` 钉住，删除前后一致。`routing`、`vendors`、`model`、`compat`、`auth`、`auth.providers`、`convert`、`config`、`antigravity_gateway` 九个包入口不再转发任何名字；`native_api` 只留 `NativeProxyHandler`、`register_native_api_routes`、`ExtractionResult`、`extract_usage`，后两个首次访问时加载三家抽取器，这个副作用要保留。

**后续防范**

- 删名字前先全仓 `git grep`，收尾再搜「向后兼容别名」「deprecated」「re-export」和各包 `__all__`：只照审计清单删时，同类漏了 9 处；
- 改包入口或导入顺序后，每个模块要在全新进程里单独导入一遍，同一进程里循环导入会被掩盖。

**同类问题影响与处理注意事项**

- `from coding.proxy.model import UsageInfo` 这类从包入口导入的写法现在会 ImportError，要改成 `from coding.proxy.model.vendor import UsageInfo`；
- 尚未处理：只剩测试在用的函数、没人读的参数与字段、`routing/executor.py` 里的两个旧名字、`vendors/base.py` 对三个 Copilot 诊断类的转发（要和 `model/vendor.py` 里的重复定义一起删）。

<a id="I-031"></a>
## I-031：锁文件里 7 个包共 65 条公开漏洞；逐包升级

**问题描述**

OSV 查 `uv.lock`：certifi、anyio、starlette、idna（运行时）与 filelock、virtualenv、pytest（开发）共中 65 条，含 2 条严重。升级后 0 条。

**表因根因**

锁文件停在漏洞公开前的版本，`uv sync` 一直按它装。

**处理方式**

只改 `uv.lock`，逐包提交。取同大版本线里发布满一周的最新版。filelock 例外，3.28.0 → 4.7.0 跨大版本：3.x 没有修复版，最后一批到 4.3.0 才修完。starlette 升到 1.11.2 前，用新旧两套依赖各起一个代理对比：差别在静态文件的 Range / `If-None-Match: *` / 405 头、路径末尾 `%0A` 回 404、原生透传对 `%3F` 不再拼两遍查询串。

**后续防范**

- `uv lock -P <包>` 会尽量保住其它包的旧版本：anyio 因此停在 4.14.2（4.15 起要求更新的 typing-extensions），输出里不提示。逐包核对最新版，用 `-P 包==版本` 写明；
- 连带升级的包默认取最新，可能发布不满一周（这次是 python-discovery 1.9.16），同样要写明版本；
- 测试碰不到 virtualenv / filelock，升完用临时的 `PRE_COMMIT_HOME` 跑一遍 `pre-commit run`，让它用新版本重建 hook 环境。

**同类问题影响与处理注意事项**

- virtualenv 21.2.4 限定 `filelock<4`，两者只能一起升；
- 升级后测试输出多一条 `StarletteDeprecationWarning`（TestClient 要换 httpx2），现在只是告警。
