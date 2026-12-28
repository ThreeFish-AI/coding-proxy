# Changelog

本文件基于 [Keep a Changelog](https://keepachangelog.com/zh-CN/) 规范维护，版本号遵循 [语义化版本](https://semver.org/lang/zh-CN/)。

## [v0.6.29](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.29) - 2026-12-28

> 本版主轴：修掉 11 个路由、记账和配置缺陷，升级 7 个有公开漏洞的依赖，删掉没人用的代码。升级后最容易察觉两件事：记下的输入 token 变小，流式中途出错不再换下一家。

- fix(routing): **流式发到一半上游出错，改回 `event: error`**（#374）：此前链上还有下一家时会换家接着发，客户端收到两个 `message_start`，两段回复拼在一起。现在只要已经向客户端发过数据就不再换家，记一次失败并回 `event: error`，要不要重试由客户端决定；这次请求不记用量（和链上只有一家时一样）。已知局限：上游在一行中间断开时，这个事件会接在半行后面；
- fix(routing): **非流式成功也算数**（#374）：此前运行中只有流式成功会清零熔断失败次数、把 token 计进配额窗口。现在非流式成功同样处理，非流式请求新计进的这部分会让配额守卫更早触发；
- fix(routing): **换家与报错**（#374）：非流式请求在后面的层都没得试（熔断、限流、能力不兼容）时，客户端收到最后一次真实的上游错误，不再是「无可用供应商层级」，依赖旧返回形态的调用方要留意；流式请求遇到没有可读 `message` 的 400 照样换下一家，不再报内部错误；429 响应体读不出消息时照样按 `retry-after` 冷却，非流式不再回 500；上游把用量写成 `null` 时照样交付，此前 Anthropic 格式的非流式请求、Antigravity 供应商和流式的 Copilot 会回内部错误或换下一家；Antigravity 与 Copilot 按请求自己的模型发送、记账和报错，并发时不再串到别的请求的模型上；
- fix(usage): **输入 token 不再把缓存算两遍**（#374）：OpenAI、Gemini 口径的上游（`/api/openai/*`、`/api/gemini/*`、`/api/antigravity/*` 和流式的 Copilot）此前把缓存命中部分在「输入」和「缓存读」里各记一遍，现在输入只记没命中缓存的部分。同样的请求，记下的输入 token 变小，Dashboard 和 `coding-proxy usage` 里的 Token 总量、费用估算跟着变小；历史记录不回填，跨版本对比会有断层。配额守卫（含周配额）按同一口径计数：Copilot 流式请求计进窗口的量变少，守卫会更晚触发，自己设过 `token_budget` 的要重估，想保持原来的触发点就下调；升级时窗口里已有的旧记录仍按旧数计，滚出窗口后才完全按新口径。Copilot 流式响应里的 `usage.input_tokens` 也改成不含缓存（缓存单列在 `cache_read_input_tokens`），缓存数未知时 `message_start` 先报 0，结尾的 `message_delta` 给净值；
- fix(config): **配置与管理接口校验**（#374）：模型并行度只收 1 到 20 的整数，以前存进去小于 1 的值按默认值跑（此前这类请求会一直排队）；日志级别统一转大写，认不出的不让保存，以前存进去的坏值按 `INFO`（此前小写或认不出的级别会让服务起不来）；YAML 顶层字段留空（如 `pricing:`）按默认值处理，不再启动失败；改并行度（`PUT /api/concurrency`）和会话绑定（`PUT /api/session-vendor`）两个接口收到形状不对的请求体或字段回 400（此前有的回 500，并行度接口还会照收 `true` 和数字型模型名）；
- refactor: **删掉没人用的代码**（#373）：`coding-proxy` 命令、HTTP 路由和配置键不变。在 Python 里直接导入内部模块的脚本要改成全路径：`coding.proxy` 下的 `routing`、`vendors`、`model`、`compat`、`auth`、`auth.providers`、`convert`、`config`、`antigravity_gateway` 九个包入口不再转发子模块里的任何名字（如 `from coding.proxy.model import UsageInfo` 要写成 `from coding.proxy.model.vendor import UsageInfo`），第十个 `coding.proxy.native_api` 只保留 `NativeProxyHandler`、`register_native_api_routes`、`ExtractionResult`、`extract_usage` 四个名字，`register_extractor` 等其余五个要从子模块导入；`coding.proxy.vendors.copilot_urls` 删除、改从 `coding.proxy.vendors.copilot_models` 导入，`BackendTier`、`ModelConcurrencyLimiter` 等旧名字删除；
- build(deps): **升级 7 个有公开漏洞的依赖**（#375）：改的是 `uv.lock`，从源码用 `uv sync` 安装会跟着换；`pip`、`uv tool` 安装的依赖版本在安装时解析，本版没有改版本下限。随 Web 框架升级，几处边角行为跟着变：末尾带换行（`%0A`）的路径回 404，原生透传路径里带转义的 `?` 时查询串不再拼两遍，静态文件的 `Range` 处理更贴近 RFC；

## [v0.6.28](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.28) - 2026-12-22

> 本版主轴：Overview「Model Calling 实时状态」存在活跃调用的子模块行以语义绿高亮显示，空闲行保持默认样式。

- feat(dashboard): **Model Calling 活跃调用子模块语义绿高亮**（#371）：此前卡片中所有模型行外观一致，在途/监控模型较多时不易一眼分辨当前正在调用的模型。现新增 `_mcIsActive` 判定（在途 `in_use > 0` 或当前排队 `pending > 0`），覆盖路由 tier（含 `limited` 与 `monitor` 模式）及 Antigravity `passthrough` 透传行；活跃行整块以语义绿底色（`rgba(63,185,80,.12)`）、左侧 3px 绿条及绿色在途数字高亮（使用 `box-shadow: inset` 保持网格与对齐零抖动），`0` 活跃行（含仅「曾排队 N」但当前无在途与排队的行）保持默认样式不变；
- test / docs: `tests/test_dashboard_overview.py` 补充 CSS 规则、`_mcIsActive` 边界与 DOM 状态切换覆盖；[dashboard.md](docs/guide/dashboard.md) 同步活跃高亮口径；

## [v0.6.27](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.27) - 2026-12-22

> 本版主轴：Overview「Model Calling 实时状态」显示 Antigravity 经 gateway 透传的在途模型调用。

- feat(dashboard): **Model Calling 显示 Antigravity 在途调用**（#369）：此前卡片只读路由 vendor 的并发槽位，Antigravity 走 `/api/antigravity/*` 字节透传、不经路由，在途调用一直看不到。现 gateway 对 `generateContent` / `streamGenerateContent` 按信封 `model` 只计数、不限流（从连上游算到 SSE 流结束，控制面请求不计），`/api/status` 新增 `passthrough` 字段输出，卡片把这些行接在路由 vendor 之后，显示为 `Antigravity`、「仅监控」样式、没有修改入口；
- docs: 按 Antigravity 2.41.1 纠正 [config-reference.md](docs/arch/config-reference.md) §12、[api-reference.md](docs/guide/api-reference.md) §14、[subscription-status.md](docs/arch/subscription-status.md)、[user-guide.md](docs/user-guide.md) §4.8 的覆盖范围：当前桌面版的模型调用经 `CLOUD_CODE_URL` 进入代理，2.32.1 等旧版只接管控制面；[dashboard.md](docs/guide/dashboard.md)、[api-reference.md](docs/guide/api-reference.md) §5 同步透传行与 `passthrough` 字段，issue.md 补充 I-011；

## [v0.6.26](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.26) - 2026-12-21

> 本版主轴：Sessions 页标题不再被 Orca 注入模板占位，续接、派发、交接等会话直接显示用户输入或任务摘要。

- fix(session-title): **拆包 Orca 注入模板**（#367）：Orca 把上下文续接、派发 worker、跨 Agent 交接、后台记忆整理等模板作为首条 user 文本发出，此前整段模板被当成用户输入成题（如 `[Conversation context carried over…]`、`You are working inside Orca…`）。现续接取结束标记后的新消息（Agent 邮件取 `Subject:`），派发取 `=== TASK ===` 任务正文，交接成题 `[续接] <原会话名>`，记忆整理成题 `[记忆整理] …` 并归入辅助会话；分支命名 / 会话命名载荷里的同类模板一并拆包。CC、PI、Antigravity 三条链路共用；
- fix(session-title): PI 调用 Skill 时标题合成 `/名称 参数`，不再是整份 SKILL.md；`<browser_instruction>`、`<local-command-caveat>` 噪声块整块剥离；
- feat(scripts): `backfill_session_titles.py` 新增 `--only-dirty`：只修按现行规则重推不等于自身的存量标题，数据源覆盖 CC / Antigravity / PI 本地转录，推不出则保持原样；
- docs: [routing.md](docs/arch/routing.md) 同步模块职责，issue.md 登记 I-028；

## [v0.6.25](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.25) - 2026-12-17

> 本版主轴：熔断、限速、配额与 token 过期改为计入系统睡眠时间，合盖唤醒后不再因熔断未到期持续报 400「无可用供应商层级」。

- fix(routing): **合盖睡眠后熔断按实际经过的时间恢复**（#365）：此前熔断恢复、限速截止、配额滑动窗口与 OAuth token 过期都用 `time.monotonic()` 计时，它在 macOS 上是 `mach_absolute_time()`、在 Linux 上是 `CLOCK_MONOTONIC`，系统睡眠期间都不走，合盖前触发的熔断要等清醒时间凑够恢复时长才到期（实测合盖 92 分钟后，300s 的熔断只计了约 260s，开盖仍报 400，要手动「状态复位」）。现统一改用新增的 `clock.monotonic()`：macOS 取 `CLOCK_MONOTONIC`、Linux 取 `CLOCK_BOOTTIME`，都计入睡眠时间，其他平台退回 `time.monotonic()`；Copilot / Antigravity 的 token 在睡眠中跨过有效期后同样按过期处理，不再把过期 token 发给上游；请求耗时统计不变；
- test: 新增平台选钟用例（含 macOS / Linux 真机断言）与熔断、token 两条睡眠回归用例，既有测试的时间基准统一改为 `clock.monotonic()`；
- docs: [routing.md](docs/arch/routing.md) 补计时口径，[design-patterns.md](docs/arch/design-patterns.md) 同步代码片段；

## [v0.6.24](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.24) - 2026-12-17

> 本版主轴：修复 Claude Code 2.1.346 起新会话标题被写成命名指令文本的回归。

- fix(session-title): **会话标题不再被 CC 标题探测指令污染**：CC 2.1.346 起压缩后续跑的会话，`generate_session_title` 探测请求的首条 user 文本在指令句前多出 `<tools-used-before-summary>` 压缩占位块；该块不在噪声白名单，探测识别锚点（`^Write the title in`）漏匹配，整段指令被当成真实首条输入写库，且因「首条非空标题胜出」后续真实消息无法覆盖（实测 12-13 起污染 28 个会话）。现将该标签入 `_NOISE_TAG_PATTERN` 白名单，剥离后探测消息被正确识别并跳过，标题由后续真实输入延迟补写；
- test: 新增裸占位块（纯探测不成题 / 后接真实输入取真实输入）与 `<system-reminder>` 包裹两种形态的用例；

## [v0.6.23](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.23) - 2026-12-10

> 本版主轴：订阅状态对 GLM / Antigravity 的额度查询从「Dashboard 刷新即探测」改为按需探测，供应商闲置时不再空打未文档化端点。

- feat(dashboard): **订阅额度按需探测**：此前 Overview 每 10 分钟刷新（含多页签、切页签）都打 `retrieveUserQuotaSummary` / 智谱监控端点，一个挂着的页签不管有没有人用都 7×24 每天探测 144～288 次；现 GLM 与 Antigravity 改为：供应商闲置（上次探测后无成功流量）永不重探并缀「更新于 Xm」、有流量时距上次探测 ≥ 15 分钟才重探、失败按 2→5→15→60 分钟阶梯退避（凭证失效不再按周期空打）；活动信号由 vendor 通道上游 2xx 抵达时打点（`routing/subscription_signals.mark_vendor_active`，Antigravity IDE 透传仅 `generateContent` 打点）；
- feat(dashboard): **人工刷新入口**：订阅卡新增「↻ 刷新用量」按钮，顶部「⟳ 刷新」点击时同样带 `?force=glm,antigravity` 无条件重探；10 分钟自动刷新与切页签不带 force；
- docs: [subscription-status.md](docs/arch/subscription-status.md)、[dashboard.md](docs/guide/dashboard.md)、[api-reference.md](docs/guide/api-reference.md) 同步探测策略、`force` 参数与 `updated_at` 字段；

## [v0.6.22](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.22) - 2026-12-09

> 本版主轴：Overview「订阅状态」的 Antigravity 行补上 Gemini 用量，不再只有 Claude+GPT。

- fix(dashboard): **订阅状态 Antigravity 补 Gemini 窗口**：配额汇总端点 `retrieveUserQuotaSummary` 并非对所有账号都下发 Gemini 组（free-tier 实测只有 `Claude and GPT models` 一组），现缺组时回退 `fetchAvailableModels` 的模型级 `quotaInfo`，取 `gemini-*` 模型的最小剩余比例与最早重置时间合成单个「Gemini · 配额」窗口；回退失败只记日志，不影响已取到的分组窗口；

## [v0.6.21](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.21) - 2026-12-06

> 本版主轴：Sessions 页默认折叠 harness 注入式辅助会话（会话命名 / 分支命名等），主对话不再被同标题的辅助调用混淆；中英 README 按实现校准，架构全景图换为 Archify 图。

- feat(dashboard): **Sessions 页默认折叠辅助会话**：harness 注入式调用（会话命名 / 分支命名 / 记忆压缩 / 单命令等）各自成会话，标题与用户主对话同源，排查时极易误认（如 Orca 的分支命名走 Claude Code、主对话走 PI，同一 id 下模型对不上）；现 `/api/dashboard/sessions` 每行增 `auxiliary` 标记（按标题家族标签判定，与标题提取共用 `session_title` 家族表），Sessions 页默认隐藏并提示「已隐藏 N 个辅助会话」，分页栏勾选「显示辅助会话」后带「辅助」tag 展示；
- docs(readme): 中英 README 按实现校准：安装改 `uv tool install`、OAuth provider 写法修正（`github` / `google`）、CLI 表补 `session` 命令与 `config` / `usage` / `reset` 参数、Config 分区与文档地图同步；架构全景图由 mermaid 换为 Archify 图（[docs/diagrams/routing-n-tier/](docs/diagrams/routing-n-tier/)）；

## [v0.6.20](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.20) - 2026-12-05

> 本版主轴：Models 页配价即进 Model Bind 下拉（anthropic 新型号不再需要改内置目录或 `bindable_models`），Models 页新增 Label 列美化下拉展示名，下拉按 vendor 分组排序；Model Mapping 子页签按 target 设置每模型并发度。

- fix(model-bind): **anthropic 的 pricing 行配价即进 Model Bind 下拉**：此前派生条目只取 native 系 vendor（zhipu/minimax/kimi/doubao/xiaomi/alibaba），anthropic 的 `claude-haiku-5-5` 等新型号既不在内置目录 `_ANTHROPIC`、也不派生，Models 页看得到、Session 页 Model Bind 下拉选不到；现派生条件改为「vendor 在激活链 且 model 以该 vendor 原生前缀族开头」，copilot / antigravity / gemini 等无前缀族 vendor 的行（上游回报名）仍不派生，identity 规则合成范围不变（anthropic 仍恒等透传）；
- feat(models): **Models 页新增 Label 列**：`ModelPricingEntry` 增 `label`（默认空），表格在 Model 右侧显示 Label、行展开可编辑（已保存行仅 vendor / model 锁定，label 可改）；Model Bind 下拉的 label 优先级为 `bindable_models` 显式 label > pricing 行 label（按 `offline_key` 归一互配，日期快照别名行的 label 同样生效）> 内置目录 label > model 名；
- feat(model-bind): **下拉按 vendor 分组排序**：先按归属 vendor 在激活链（`tiers`，即订阅状态页顺序）中的位次分组，组内按模型版本号降序，同版本保持内置 → pricing → config 的合成顺序；归属 vendor 不在链上的中继条目与无归属 custom 条目排最后（此前为跨 vendor 全局按版本排序）；
- feat(config): **Model Mapping 子页签按 target 设置每模型并发度**：支持并发配置的 vendor（zhipu）每条规则的 target 多一列「Concurrency」（留空 = 沿用 `default`，单元格显示「默认 N」），行展开可填 1–20；读写 `vendors.<type>.concurrency.models[target]`，与 Overview Model Calling 的内联编辑同一份数据，编辑计入该 vendor 子页签与 Model Mapping 三级页签的 dirty；anthropic 等 monitor 模式 vendor 无此列、并发不受限；全局 Model Mapping 页不加列（规则作用域为 All 时无法确定写哪一个 vendor）；
- feat(zhipu): **显式配置上限的模型预建并发槽位**：不必等首个请求就出现在 Model Calling 实时状态里（`limit=N, in_use=0`）；未显式配置的模型仍惰性创建，monitor 模式不变；
- docs: [session-model-bind.md](docs/arch/session-model-bind.md)、[config-reference.md](docs/arch/config-reference.md) 同步派生范围、label 优先级、分组排序与并发度编辑入口；

## [v0.6.19](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.19) - 2026-12-05

> 本版主轴：一次性收口 13 个存量 Issue——配置迁移（I-001）遗留的 6 个 follow-up（#282 ~ #287）、Antigravity 会话标题系列 4 个（#326 ~ #329）、发布手册过时（#311）与订阅状态真机回访（#300）；Dashboard 表格列宽随容器按比例伸缩（#354）。

- fix(Auth): **启动自动登录改读 `vendors[]`，非 TTY 托管启动不再弹浏览器**（#282）：`auto_login_if_needed` 此前只读 legacy flat 字段 `cfg.copilot` / `cfg.antigravity`，vendors 列表格式配置下永不触发；现按 vendors 中启用且未显式配置凭证的 copilot / antigravity 判定（legacy 字段经 schema 校验器迁入 vendors，两种格式同一口径），client_id / secret 优先取 vendor 条目。stdin 非 TTY（systemd / launchd / 容器）整体跳过——GitHub device flow 轮询最长会阻塞启动 5 分钟；
- fix(Auth): **Google OAuth 回调等待改为 asyncio + 超时，`POST /api/reauth/google` 不再卡死整个代理**（#283）：此前 `HTTPServer.handle_request()` 在事件循环内同步等待最多 2 分钟；现 `asyncio.start_server` 绑定 loopback 随机端口、`wait_for` 超时、请求读取带上限，全程不阻塞其他协程。授权链接 / 设备码经 `on_prompt` 回传：`GET /api/reauth/status` 进行中带 `prompt`，`coding-proxy auth reauth` 在终端打印并等待结果（`--wait`），Overview 的 copilot / antigravity 行新增「🔑 登录」入口与「等待授权」胶囊（链接 / 设备码可直接点击）；
- fix(Auth): **tokens.json 原子写且多进程不再互相覆盖**（#284）：`TokenStoreManager.set` / `remove` 写前重读磁盘、只改本 provider（server 持有的过期快照不再把 CLI 刚写入的 token 覆盖回旧值），落盘复用 `write_private_atomic`（同目录 0600 临时文件 + `os.replace`），消除「先按 umask 建出宽权限文件再 chmod」的窗口；
- feat(Dashboard): **Overview 拖拽排序 / 并行度内联编辑写穿 config.db，重启不丢**（#285）：`PUT /api/tier-order`、`POST /api/reset` 带 vendors、`PUT /api/concurrency` 在运行时生效的同时分别写入 `tiers` / `vendors.<type>.concurrency.models`，不做 generation 热切换（熔断 / 配额 / 限流运行态保留），`running_revisions` 与运行中的 `ProxyConfig` 同步对齐（Config 页不再提示「尚未生效」，无实质变化的保存不换代）。不可写部署（legacy 只读 / 存储未初始化）退回只改内存并在响应 `persisted=false` 说明；校验失败时存储与运行时都不动；
- feat(Config): **配置变更历史与一键回滚**（#286）：config.db schema v2 新增 `config_history`，每次成功写入（Dashboard / CLI / 运行时调整写穿 / 回滚本身）与业务写入同事务记一条（变更的 section / 密钥路径 + 写入后的非密钥 section 覆盖快照，不含密文），保留最近 50 条。`GET /api/config/history`（列表）、`GET /api/config/history/{id}?mode=after|before`（当前 → 目标差异预览）、`POST /api/config/history/{id}/rollback[?mode=]`（回到此版 / 撤销此条，走与保存相同的校验 + 热切换）；Config → System › History 页签提供入口，确认框列出字段差异。回滚只还原可编辑 section，不动密钥与 bootstrap 字段；
- feat(Security): **非 loopback 部署的管理面强鉴权 `server.remote_admin`**（#287）：「远程」= 请求 Host 或连接对端任一不是 loopback / 本机 IP（反向代理同机也能识别，须保留原始 Host）。`deny`（默认）：Dashboard / 静态 / 非透传 `/api/*` 远程一律 403，`0.0.0.0` 部署只暴露代理接口；`token`：远程管理 API 须带 `X-Coding-Proxy-Admin`（Dashboard 把 `#admin=` 片段带入的 token 附在所有 `/api/` 请求头），写穿 config.db 的运行时调整同样校验。本机访问行为不变。启动横幅对非 loopback 主机名提示远程策略；bootstrap 字段，经 CLI 修改后重启；
- refactor(Routing): **会话标题的纯文本推导抽成 `routing/session_title.py`**（#328）：CC 噪声剥离、注入式 Prompt 家族、标题探测消息识别与 Level 1 推导（约 340 行）迁出 executor，只依赖 re / html；executor 与 `antigravity_gateway.title` 共用，gateway 不再 import executor 的私有符号。`scripts/backfill_session_titles.py` 与测试的 import 点同步改为公开名称，零行为变化；
- fix(AntigravityGateway): **会话标题准入规则扩展 + 收紧三处会成垃圾标题的形态**（#329）：① 首个 user 回合任何位置带 `<COMPACTED_HISTORY>`（压缩后才被 proxy 看到的长会话）整条不成题，只有压缩块内带 `<INITIAL_USER_REQUEST>`（客户端 `buildCompactedHistory` 模板，静态取证确认存在）且内文本身是壳时取壳内文；② 桌面版 sub-agent 轨迹首条是固定说明 + `<SYSTEM_MESSAGE>\n[Message] timestamp=… sender=<父会话 uuid> priority=… content=<任务正文>`（本机 transcripts 5/5 同形），模板头部精确命中时任务正文成题，头部不符仍是 `BARE_TEXT:system_message`；③ 同一 text part 两个壳只取第一个闭合壳（此前取首个开标签到最后一个闭标签，标题带标签字面量）。DEBUG 原因码补 `request_type`，供后续按 requestType 取值核对；
- close(AntigravityGateway): **客户端自带标题不在 wire 上，`client_title` 采证移除**（#326）：对客户端二进制做静态取证——`Conversation ID: %s, Title: %s` 只被 `conversationDetailsFromScopeItem`（把「被引用的其它会话」渲染进 prompt 的 scope item）引用，自我标识行 `UserInformationSection.Content` 恒为无 Title 形态；此前按「同行的 Title」采证会在 prompt 引用其它会话时把别的会话标题当成自己的。现会话身份只认无 `Title` 后缀的行，`RequestEnvelope` 去掉 `client_title`。Antigravity 会话标题仍为用户首轮原文（与 CC 同口径）；
- fix(Dashboard): **Sessions 页对非 cc 会话的渲染**（#327）：Session ID 第二行按客户端类别生成（Antigravity / PI 显示类别，不再渲染空的「dev: · acct:」），详情行没有 device / account 时不出两个空占位；Model Bind 只对走路由链的客户端（cc / pi）生效，透传会话（antigravity / api）渲染「透传」占位，后端 `PUT /api/session-vendor` 对这类会话返回 422（此前 200 后静默不生效；无用量记录的新会话照常可绑）；
- docs(Ops): **发布手册按现行单一流水线重写**（#311）：`docs/ops/ci-cd.md` 不再描述已删除的 `promote.yml` 与「直接稳定发布」——Release 以 prerelease 创建 → build 矩阵 → 自动发 TestPyPI（`testpypi` environment 无审批）→ `pypi` environment 人工审批（1 名 reviewer、120 分钟 wait timer）后自动提升为 stable / Latest 并发布到 PyPI；以 stable 创建 Release 两个发布 job 都会被跳过且无 `workflow_dispatch`。顺带修 4 处断链 / 断锚（`framework.md` 的 pricing 路径、`design-patterns.md#composite` 与 `vendors.md#vendor-classification` 补显式锚点、`testing.md` 不存在的 `test_usage_recorder.py`）；
- docs(Issue): 订阅状态面板 Claude 被动采集回访（#300）：正式代理 v0.6.17 实测 GLM（Max 档 5h 48% / 周 27%）与 Antigravity（Gemini weekly / Claude+GPT 窗口）两家真实数据在位、无「未启用」回归；Claude 行自 15:52 重启以来无订阅流量，正确显示「等待首个请求」（v0.6.3 已实测点亮，被动链路此后未改动）；
- feat(Dashboard): 全部 `/api/` 请求经统一的 `apiFetch` 附带 admin token（与 Config 页共用 localStorage 键），为远程 `token` 模式与写穿鉴权铺路。
- feat(dashboard): **表格列宽随容器收缩（水位填充）**：Config 页列表表与 Sessions 表的列宽 token 拆为「理想宽度」与「下限」（`--col-*` / `--col-*-min`，Sessions 同理，下限 = 表头实测宽）；新增纯函数 `fitColumnWidths` 按容器宽度拟合——各列按理想宽度比例缩放，触底的列钉在下限、余下列重新分配，Σ 不超过容器宽；`ConfigTab.fitColumns` 在每次渲染后与 `ResizeObserver` 中执行（Sessions 表复用同一函数）。效果：Models 页定价表从约 1130px 以下就出横向滚动条，降到约 870px（Σ表头下限）以内都无滚动条、表头无截断，列随浏览器宽度动态伸缩；只有容器窄于 Σ下限 才滚动。实测 `table-layout: fixed` 下 `<col>` / `<th>` 宽度含 `min()` / `max()` 会被浏览器当作 auto，纯 CSS 方案不可行，故走 JS；
- fix(dashboard): **列宽变化后立即同步截断 tooltip**：`syncTruncTitles` 改为可指定范围（Config 根 / 任意表格容器），每次拟合后为溢出的单元格与表头补 `title`、不再溢出时撤掉，不再等悬停；Sessions 表同样走这条路径；

## [v0.6.18](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.18) - 2026-12-08

> 本版主轴：Models 页按 vendor 拆成子页签，每个 vendor 一张独立定价表；Dashboard 全局的 vendor 展示名统一首字母大写。

- feat(dashboard): **Models 页按 vendor 拆分子页签**：Anthropic / Zhipu / Kimi … 各占一个子页签、一张只列本 vendor 定价行的表（与全局同一份数组，走 `listBlock` 过滤视图原位回填，保留真实下标）；子页签顺序 = Vendors 页顺序（tiers enum）在前、其余按出现顺序，一行都没有时退回全部 vendor 类型；「添加」的新行默认归当前 vendor；「隐藏已下线」开关跨页签共用，但计数按当前 vendor；子页签带按 vendor 计的 dirty / error 圆点；URL 为 `section=models.<vendor>`，`focusError` 对 `pricing.<idx>` 先切到该行 vendor 的子页签再展开（被「隐藏已下线」遮住的出错行先恢复显示）；保存栏范围点名到 `Models › Zhipu`；
- style(dashboard): **vendor 展示名全局首字母大写**：Config 页 `prettyName` 下沉到纯函数区并覆盖所有可见文案——定价表 Vendor 列、Model Mapping 的 Vendor Scope 列与说明、Title Bindings 的 Vendor 列、vendor 枚举下拉选项（`tiers` / `*.vendors` / `*.tiers`）、Tiers 的 In chain aria-label、保存栏范围、确认框与撤销文案、差异清单分组名、保存后果清单（熔断 / 限流 / 配额 / 移除 vendor）；Overview 的 `vendorShortName` 统一出口：Model Calling 行与并行度编辑 aria-label / 播报、无订阅对应的 tier 行名与拖拽 aria-label、路由状态 tooltip、图表与 Sessions 的 `cc | Zhipu` / `pi | Zhipu` / `api | Anthropic` 标签（api 系仍去 `-native` 后缀）。品牌有自己的大小写时以品牌为准（`OpenAI` / `MiniMax`，Config 页 `BRAND_NAME` 与 Overview 同名表两处同步）；配置键、`data-vendor`、URL 段、复制用键与保存载荷仍为原字面量；注册表文案「仅 openai 生效」同步改为 OpenAI；

## [v0.6.17](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.17) - 2026-12-08

> 本版主轴：修复 Models 页「隐藏已下线」视图下「下线」落错行；热切换不再重置 Dashboard 拖拽调整的 Vendors 优先级；旧 generation 强制关闭时的 `ReadError` 日志可读性；README Quick Start 补齐 PI 接入。

- fix(dashboard): **「隐藏已下线」视图下「下线 / 上线 / 移除」按真实下标落行**：`listBlock` 把过滤视图的视图下标传给行内按钮与 `deletable`，而 Pricing 的「下线」按它取 `S.work.pricing[i]`，上方有隐藏行时点「下线」落到别的行、最后一行可见行则无事发生，未保存的新行在该视图下还丢了「移除」按钮；现 `rowActions` / `deletable` 与 `fields` 一致改传真实下标。顺带修复过滤视图里「移除」一行后原位回填在数组尾部留下 `undefined`（Model Mapping 按 vendor 拆页同样受影响）；
- fix(generations): **热切换保留运行时调整的 Vendors 优先级顺序**：Dashboard 拖拽调整的优先级此前每次保存 Config 换代都回到配置的 tiers（与重启等同），只在 `reset_runtime` 里提示一句；现在与 session 绑定同一窗口迁移——配置侧 tiers 顺序未变时带到新 generation，Config 里改了 tiers 顺序 / 增删 vendor 时仍以配置为准并保留提示；
- fix(logging): **`stream failed` 日志补异常链**：httpx 传输异常常无文案（旧 generation 排空超时强制关闭时其上仍挂着的流抛 `ReadError`，底层是 anyio `ClosedResourceError`），现空文案时沿 `__cause__` 链给出底层类型名，可一眼区分「上游断流」与「本地关闭 client」；熔断器快照 `failures=N/M` 标注为「计入本次失败前」的值（第一条 0/3、第二条 1/3 并非计数丢失）；
- docs(readme): **Quick Start 重写**：默认链路 `zhipu → anthropic → copilot → antigravity` 与 Zhipu key 两种配置方式；Claude Code（`ANTHROPIC_BASE_URL`）与 PI（Dashboard → Config → Clients 一键写入 `models.json`，或手工贴 provider 片段；`/logout anthropic` 前置提醒）接入步骤；Dashboard 页签说明与实现对齐；

## [v0.6.16](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.16) - 2026-12-05

> 本版主轴：Models 页可拖拽排序、可隐藏已下线行，URL 段名与页签文案对齐（`section=models`）；修复「已下线的 haiku-4.5 仍在 Model Bind 下拉可选」；`coding-proxy stopped` 日志不再在每次保存配置时误报。

- fix(model-bind): **下线状态按模型别名匹配，日期快照后缀不再让下线失效**：此前 pricing 行与 Model Bind 目录按模型名**精确字串**互配，pricing 行记的是上游实际返回的模型名（anthropic `claude-haiku-4-5-20251001`、copilot `claude-haiku-4.5`），而目录条目用族名 `claude-haiku-4-5`，于是 Models 页对该行点「下线」后 haiku-4.5 仍留在 Sessions 的 Model Bind 下拉里；新增 `offline_key()` 归一（转小写、`.` → `-`、去掉尾部 `-YYYYMMDD`）后再聚合「任一行下线即下线」，归一仅用于下线判定，目录条目与派生条目的模型名不变；Models 页说明文案补齐匹配规则；
- feat(dashboard): **Models 页定价行可拖拽排序**：`listBlock` 的 Order 列新增拖拽手柄（HTML5 DnD，事件委托在 Config 根节点、只从手柄发起、限定同表内落下，落点行上/下沿高亮），与 ↑/↓ 等价、只读态不出手柄；pricing 改为有序列表，行序即保存的表内顺序；保存栏对「仅行序变化」计 1 处修改，确认框给一条「顺序：a → b ⇒ b → a」（此前按行键配对的 diff 看不到行序变化）；
- feat(dashboard): **Models 页「隐藏已下线」开关**：按 `online=false` 过滤视图（隐藏中带数量「显示已下线（N）」，`aria-pressed`），仅影响本页视图、按浏览器记忆（localStorage），不改保存内容与 Model Bind；
- fix(dashboard): **过滤视图原位回填覆盖行**：`listBlock` 过滤视图（Model Mapping 按 vendor 拆页、Models 隐藏已下线）写回时假设非视图行都在末尾，被过滤的行夹在中间时会覆盖 / 复制相邻行（Model Mapping 中交错的不同 vendor 规则同样受影响）；改为按全量下标逐位回填；
- refactor(dashboard): **Config 页 URL 段名与页签文案对齐**：配置键 `pricing` 的页签叫 Models，深链接改写 `?tab=config&section=models`（写回 URL 用 `models`，读取仍接受旧写法 `pricing`）；
- fix(logging): **`coding-proxy stopped` 只在进程真正停止时打印**：该行此前在每个 generation app 的 lifespan 末尾打印，Dashboard 每保存一次配置就热切换一代、就打一条，看起来像进程频繁挂掉；现降为 DEBUG，进程级 `coding-proxy started` / `stopped` 改由 `GenerationManager` 的 ASGI lifespan 首尾各打一次；

## [v0.6.15](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.15) - 2026-12-04

> 本版主轴：Config 页页签层级规范化——各一级/二级页签下的子模块统一以二级/三级子页签导航（Vendors › Zhipu › General / Model Mapping / Circuit Breaker…，Sessions › Policies / Bindable Models…，System › Server / Logging…），vendor 名首字母大写；PI 跳过凭证依赖层的日志去重；Sessions 表格彻底消除横向滚动。

- refactor(dashboard): **Config 页子模块改为二级/三级子页签**：新增通用三级页签机制（`sectionTabs` / `goSection`，单模块不出页签，切换上下文复位），`S.sec` 状态 + URL 末段 `section=<pill>[.<sub>].<sec>`（如 `vendors.zhipu.model_mapping`、`session_policies.bindable`、`system.auth`）；① Vendors › vendor：**General › Model Mapping › Circuit Breaker › 其余分组**（Concurrency / Credentials…）各为三级页签，只渲染当前模块，页签带 dirty/error 圆点；② Vendors › Native API：按 provider（Openai / Gemini / Anthropic）分三级页签；③ Sessions：**Policies › Bindable Models › Title Bindings › Exempt Prefixes** 二级页签；④ System：**Server › Logging › Database › Auth › Migration** 二级页签（Migration 独立成页）；错误定位（`focusError`）按路径自动切到所属页签；Models / Failover / Clients 子页签内为单模块，不出页签；
- style(dashboard): **vendor 页签名首字母大写**：Zhipu / Anthropic / Copilot / Kimi / Minimax / Doubao / Xiaomi / Alibaba / Openai / Gemini / Anthropic（`data-vendor` 仍为原始名，仅展示层 `prettyName`）；
- fix(routing): **PI 跳过凭证依赖层的日志去重**：`client_category=pi: skip credential-dependent tiers ['anthropic']` 此前每个请求都打一条 INFO，现同一（client_category, 被跳过 tier 集合）仅首次 INFO、之后降为 DEBUG（「全部层都依赖凭证」的 WARNING 同理）；
- fix(dashboard): **Sessions 表格彻底消除横向滚动**：实测 1321px 视口下溢出 5px，根因是 Success 单元格 `overflow: visible`、「100%」+ 56px 进度条不可压缩（需 ~124px）而列只分到 98px，进度条探出列外触发滚动条；`--s-success` 88 → 124px、`--s-title` 110 → 96px（合计 1092px）；

## [v0.6.14](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.14) - 2026-12-04

> 本版主轴：Config 页信息架构重组（Tiers / Model Mapping 并入 Vendors 子页签、一级页签重排为 Vendors › Models › Clients › Sessions › Failover › System、Clients 按客户端分子页签）；Model Bind 下拉按模型版本新旧排序、`bindable_models` 不再「空清单即禁用」；Dashboard 顶栏与 Sessions 表格适配小屏。

- refactor(config): **`bindable_models` 空清单 = 不做定制，不再是「整体关闭」开关**：此前 `session_policies.bindable_models` 为空会让 Model Bind 下拉连同内置 vendor 目录、Pricing 派生条目一起消失（默认 yaml 只能靠 3 条 Claude 占位条目绕开）。现在空清单时下拉照常为「内置目录（按激活 vendor 过滤）∪ Pricing 配价的 native 模型」，该清单只负责定制：同名条目覆盖 label/tiers、`exclude: true` 剔除内置条目、纯自定义条目新增；`PUT /api/session-vendor` 去掉「disabled」分支，默认 yaml 占位条目删除，字段描述与 UI 文案同步；
- feat(model-bind): **下拉按模型版本新旧排序（越新越靠前）**：新增 `model_version()` 从模型名解析「主.次」版本（兼容 `.`/`-` 分隔：glm-5.3-flash → 5.3、claude-opus-4-8 → 4.8、minimax-m2.7 → 2.7），合成目录全局降序、解析不出版本的排最后；前端 Model Bind 下拉由按 vendor 分 `optgroup` 改为平铺单层列表（分组会打乱全局顺序），vendor 以后缀形式随 label 显示；Pricing 页下线（`online: false`）的模型继续不进下拉；
- fix(model-bind): **anthropic 出链但 copilot / antigravity 仍在链时，claude-* 条目保留在目录**：此前热切换把 anthropic 移出 tiers 后，已绑 Claude 模型的会话会被误判「不在清单」而丢弃模型覆盖；新增 `_FAMILY_RELAY_VENDORS` 中继判定（归属 vendor 出链、模型家族仍由链上中继 vendor 承接的内置条目照常进目录，`exclude` 对其同样生效），执行器链头跳过出链 vendor、沿用全局顺序；
- refactor(dashboard): **Config 页信息架构重组**：① `Tiers` 迁入 Vendors 首个子页签；② `Model Mapping` 按 vendor scope 拆到各 vendor 子页签（General 与 Circuit Breaker 之间；作用域 All 的规则每个 vendor 页可见、点名某 vendor 的只在页内可见，底层同一份数据原位编辑，`listBlock` 新增过滤视图模式），在该页新增的规则默认作用域为当前 vendor；③ 一级页签重排为 **Vendors › Models › Clients › Sessions › Failover › System**（`Pricing` → `Models`，`Session Policies` → `Sessions`）；④ Clients 按客户端分子页签（cc / pi / Antigravity Gateway）；URL 体系统一为 `section=<pill>` / `section=vendors.<sub>`（tiers | native_api | vendor）/ `section=clients.<cat>`，移除旧链接兼容层；dirty/error 圆点与保存范围文案按新归属映射；
- feat(dashboard): **顶栏与 Sessions 表格适配小屏**：「上次刷新」时间移到顶栏中央，Overview / Sessions / Config 与刷新按钮固定靠右；Sessions 分页新增每页行数选择（12 / 24 / 48 / 96，默认 12）；Sessions 列收窄（Session ID / Last Active / Success / Model Bind / Client），Model Bind 与 Client 前移到 Last Active 之后，11 列合计 1070px 小屏免横向滚动（Sessions 列宽改用 `--s-*` 独立 token，与 Config 共用的 `--col-*` 解耦）；

## [v0.6.13](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.13) - 2026-12-04

> 本版主轴：PI 调用自动跳过 Claude Code 订阅层直接路由 GLM 等第三方；Dashboard 用量统计按客户端类别拆分，PI 会话标签修正；Config 页 Antigravity 并入 Clients、Native API 并入 Vendors 子项。

- feat(routing): **PI 等非 CC 客户端自动跳过 Claude Code 订阅层**：anthropic vendor 是透明代理（凭证来自客户端请求头的 Claude Code OAuth 登录态），PI 未登录订阅时路由链先发 anthropic 必然 401——既浪费必败请求，又推高该层熔断/限速状态、拖慢到 GLM 的故障转移。现在 `BaseVendor` 新增 `requires_client_credentials` 属性（AnthropicVendor 为 True），executor 按 UA 识别的 `client_category` 过滤路由链：非 cc 类别自动剔除凭证依赖层，PI 直接以 zhipu（GLM Coding Plan）为链头，全凭证层时保底不过滤并记 WARNING；同时 `SessionPolicyMatch.client_category` 由「预留不生效」转为真正生效，可显式配置 pi 策略控制 vendor 顺序与模型（Config 页 Session Policies 条目新增 Client Category 编辑字段）；新增单测七用例与应用级集成测试（PI UA 跳过 anthropic、CC UA 不回归、client_category 落库并经 Sessions/Timeline API 聚合可见）；
- fix(dashboard): **用量统计按 client_category 拆分，PI 会话标签修正**：Overview 四张图表（请求量趋势、供应商分布、Token 趋势、模型 Token 趋势）改按 vendor + client_category 拆分数据系列——同一 vendor（如 zhipu）承接 cc 与 pi 流量时各自成线/扇区，pi 用量不再被合并进「cc | zhipu」；Sessions 页 VENDORS 列改用会话的 `client_categories` 决定前缀，PI 会话正确显示「pi | zhipu」而非「cc | zhipu」；api 系 vendor 标签自带前缀不拆分；
- refactor(dashboard): **Config 页 Antigravity 页签并入 Clients**：antigravity_gateway 本质是客户端接入方式（antigravity 客户端 → 本代理网关），与 cc/pi 接入产物归在同一页签，pill 总数减一；dirty/error 圆点映射 Clients pill，保存确认文案显示「Clients › Antigravity Gateway」，旧 `?section=antigravity_gateway` 深链接兼容跳转到 Clients；
- refactor(dashboard): **Config 页 Native API 并入 Vendors 子项**：顶层 pill 再减一，Native API 作为 Vendors 页签内的子 pill 展示（dirty/error 圆点映射 Vendors pill，保存确认文案显示「Vendors › Native API」），旧 `?section=native_api` 深链接兼容跳转到 Vendors › Native API；

## [v0.6.12](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.12) - 2026-12-04

> 本版主轴：PI CLI 接入 coding-proxy，与 Claude Code 等同走 `/v1/messages` 主链路；Config 页新增 Clients 接入管理。

- feat(clients): **PI CLI（pi.dev）接入，用量按 UA 自动归因**：PI 的 Anthropic 通道原生说 Anthropic Messages 协议，经 `~/.pi/agent/models.json` 把内置 anthropic provider 指向本代理后，与 Claude Code 复用同一条 vendor 路由链（模型映射、N 级 failover、Model Bind、用量成本统计全部等同生效）；代理按 User-Agent 自动归因客户端类别（`claude-cli/` → `cc`、`pi/` → `pi`，未命中回退 `cc`），`client_category` 识别规则收拢到新增的客户端注册表 `clients.py`（SSOT），后续接入其他 Coding Agent 客户端只需追加一条 descriptor；PI 的 `models.json` 产物内置 compat 两键，让其发送 `x-session-id`，Sessions 页会话归因与 Model Bind 因此对 PI 激活（#337）；
- feat(dashboard): **Config 页新增 Clients 页签**：展示每个客户端的接入产物（env 块 / models.json 片段）与复制按钮，PI 支持一键合并写入 `~/.pi/agent/models.json`（幂等、写入前自动备份、损坏文件拒绝覆盖），新增 `GET /api/dashboard/clients` 与 `POST /api/dashboard/clients/{category}/setup` 端点（admin 鉴权）（#337）；
- docs(clients): quickstart 补「接入其他 Coding Agent 客户端」小节，api-reference 补 `/v1/messages` 的 UA 归因说明与 Clients 接入 API 章节；README 首图徽标更新为 v0.6.12（#337）；

## [v0.6.11](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.11) - 2026-12-04

> 本版主轴：Model Bind 绑定的模型出现故障时，不再直接报错，而是回退到其他 vendor 的同档模型。

- fix(model-bind): **绑定模型的 vendor 故障时按订阅顺序回退到同档模型**：此前给会话设了 Model Bind 后，绑定模型出现 429、529、额度用光时错误直接返回客户端，归属 vendor 熔断时返回 400；现在归属 vendor 仍排第一，其后按订阅状态顺序接其余 vendor，故障时回退到它们的同档模型（GLM-5.4 对应 Opus，GLM-5.3-Flash 对应 Sonnet，以此类推），归属 vendor 恢复后下一个请求自动回到它。档位由现有 `model_mapping` 反查，不新增配置：默认映射里 zhipu 的 opus 档指向 `glm-5.2`，要让 GLM-5.4 对应 Opus，需在 Config 页把 `claude-opus-.*` 的 zhipu 目标改为 `glm-5.4`，查不到档位时回退 vendor 收到客户端原模型，行为同 Default。归属 vendor 不认识绑定模型时跳过，无归属的自定义模型只让认识它的 vendor 接单；回退接单记 INFO `Model Bind fallback`；全链不可用的报错点明绑定模型（#334）；
- docs(model-bind): `docs/arch/session-model-bind.md` 重写绑定语义并嵌入决策流图（`docs/diagrams/model-bind-failover/`），`config-reference.md` 同步，`docs/.agents/issue.md` 登记 I-018；README 首图徽标更新为 v0.6.11（#334）；

## [v0.6.10](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.10) - 2026-12-03

> 本版主轴：Antigravity 会话在 Sessions 页显示标题，不再是「–」。

- feat(antigravity): **Antigravity 会话在 Sessions 页有标题**：透传通道此前只旁路记账、从不写标题，4 个 Antigravity 会话全部无标题；现在从首个 user 回合的 `<USER_REQUEST>` 壳内原文成题（与 CC 会话同为用户首轮原文口径，600 字上限、空白折叠、共用 `title_exempt_prefixes` 豁免），写入放在响应后的记账路径，写失败只记 WARNING、不影响透传；压缩摘要、sub-agent 父 prompt 等无壳文本不成题，这类会话保持「–」，升级前已存在的未压缩会话续聊一轮自动补写（#331）；
- docs(antigravity): user-guide §4.8、api-reference §14、config-reference 与 `config.default.yaml` 注明标题来源与两个标题配置键的作用域；`docs/arch/testing.md` 补测试矩阵行；`docs/.agents/issue.md` 登记 I-017；README 首图徽标更新为 v0.6.10（#331）；

## [v0.6.9](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.9) - 2026-12-01

> 本版主轴：Overview 趋势图的三个页签改用英文名称。

- feat(dashboard): **Overview 趋势页签更名**：「请求量」「Token（按供应商）」「Token（Vendor / 模型）」改为 Requests、Token / Vendor、Token / Model，页签条总宽由 378px 收到 316px；同时钉住页签行高（`line-height: 18px`），避免纯英文标签使页签行矮 2px、与右侧「近 N 天」的基线错开 1px；`docs/guide/dashboard.md` 的图表表同步（#323）；
- docs(dashboard): README 首图按更名后的页签重拍，版本徽标更新为 v0.6.9（#323）；

## [v0.6.8](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.8) - 2026-11-28

> 本版主轴：Overview 订阅状态只有 3 行时，供应商请求分布卡不再把整行撑高，两卡等高、无留白。

- fix(dashboard): **供应商请求分布卡与订阅状态卡等高**：订阅状态只有 3 行时，分布卡图形区的最小高度（250px）高过订阅卡，整行被撑高，订阅卡底部留白约 81px；下限改为 180px，3 行订阅时两卡同为 269px，环图随之缩小，4 行、8 行订阅与窄屏堆叠档的版面与改前一致（#320）；
- docs(dashboard): README 首图版本徽标更新为 v0.6.8；`docs/.agents/issue.md` 登记 I-016（#320）；

## [v0.6.7](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.7) - 2026-11-28

> 本版主轴：Dashboard 的 Overview 与 Config 两个页面各做了一轮体验改造；Model Bind 的可绑定模型目录补上 GLM 5.4，并改为内置、pricing、手配清单三源合成。

- feat(dashboard): **Overview 简化改造**：页高（1440 宽）减少约 34%。KPI 合成一条 strip，副行统一为「近 N 天」口径；Model Calling 改为列对齐的 meter list（视口不少于 1280px 且不少于 3 行时排两列），模型名最多折两行；订阅状态与供应商请求分布并排一栏（1180px 以下上下堆叠）；三张趋势图合并为一个图位的三个页签（WAI-ARIA Tabs），改为真堆叠面积，请求量图补空态（#317）；
- feat(subscription-status): 订阅状态行右栏只留 vendor 的可用状态：无异常是「绿点 + 正常」，异常才用彩色胶囊（熔断 ×N / 半开 / 限速中 / 配额超限），tier 名与配额守卫用量收进悬停详情（#317）；
- fix(dashboard): 编辑 Model Calling 并行度时，10 秒轮询整体重建 DOM，半截输入被当成最终值提交（想把 10 改成 12，刚敲「1」就发出 `PUT {"limit":1}`），每次编辑还连发两个 PUT；改为按 vendor / model 键复用行节点、编辑中不重绘、单次提交、只收 1 到 20 的整数、8 秒超时兜底；上限改为可聚焦按钮，编辑一行时点另一行的上限不再要点两次（#317）；
- fix(dashboard): 自选区间的标签一律写「近 N 天」并取自实际取数的天数：接口只按天数取「截至今天的最近 N 天」，此前把起止日期写进标签会和图表对不上；刷新途中改区间不再丢，当前轮结束后按新区间补刷；分布图图例在窄列移到图下方，不再被画布右缘裁掉；趋势图与分布图补读屏文字摘要（#317）；
- feat(dashboard): **Config 页第一批体验改造**：保存结果显示在底部保存栏，成功 / 需重启 / 失败都不自动消失；确认框只在保存会产生后果时弹出（密钥写入或清空、目标地址变化清空已存密钥、有进行中的请求、熔断 / 限流 / 配额状态将重置等），并列出每个字段的新旧值；整页重绘后键盘焦点留在原控件，「添加」后新行滚入视口并聚焦；Vendors 页的「全部恢复默认」与 vendor 级「恢复默认」区分开，移除 vendor 先确认、移除表格行不确认，两者之后保存栏都提供单级「撤销」；表单 label 列加 104px 下限，640px 以下 label 与控件分两行（#316）；
- feat(model-bind): Model Bind 下拉补上 GLM 5.4，可绑定目录改为「内置目录 ∪ pricing 行 ∪ `bindable_models`」三源合成（pricing 行仅限激活链里的 native vendor）；pricing 行新增 `online` 字段，只能「下线 / 上线」、不能删除、改名或被恢复默认丢弃：下线后不进下拉、新绑返回 400，已绑会话保留并继续按锁定 vendor 路由，Sessions 页显示 `(off-list)`；Config 页 Pricing 表新增 Status 列（#315）；
- docs(dashboard): README 首图按简化后的 Overview 重拍，版本徽标更新为 v0.6.7；`docs/guide/dashboard.md` 补 Overview 各区块与 Config 页新行为，新增 `docs/design/config-tab-ux-batch1.md` 与两张 Archify 流程图，`docs/arch/session-model-bind.md`、`config-reference.md`、`subscription-status.md`、`testing.md` 同步（#315、#316、#317）；

## [v0.6.6](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.6) - 2026-11-25

> 本版主轴：Overview「订阅状态」卡片统一为单行用量格语法，文字与图形收敛成一套；用量窗口补结构化字段。

- feat(dashboard): **订阅状态卡片统一用量格语法并保证单行**：胶囊只承载状态，用量统一为「窗口短标签 + 进度条 + 百分比（订阅窗口再缀重置倒计时）」的用量格，底色与进度条按用量转黄、转红；窗口标签三家同一套（`5h` / `周` / `1d` / `7d`），Antigravity 四个窗口按模型族 `Gemini` / `Claude+GPT` 分组、组内先 5h 后 周；档位改为行名后的加粗亮字，与行名相同时不再重复显示；行名列定宽、订阅区左对齐、路由区分隔线对齐；视口宽于 960px 时每行始终单行，放不下时只在订阅区内横向滚动并保留滚动位置（#312）；
- feat(subscription-status): `GET /api/dashboard/subscriptions` 的用量窗口补 `window`（窗口类别）与 `group`（模型族短名）字段，前端不再拆上游字符串，`id` / `label` 不变（#312）；
- docs(dashboard): README 首图同步新样式，版本徽标更新为 v0.6.6（#312）；

## [v0.6.5](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.5) - 2026-11-24

> 本周期主轴：Dashboard Overview 的「订阅状态」与「供应商状态」合并为一张卡片，同一个账号一行；修复拖拽卡死与图表空态刷新两个存量缺陷。

- feat(dashboard): **Overview「🎫 订阅状态」与「供应商状态」合并为一张卡片**：同一账号一行（GLM ↔ zhipu、Claude ↔ anthropic、Antigravity ↔ antigravity），竖线左侧为订阅档位与用量窗口，右侧为该供应商的熔断 / 配额守卫 / 限速徽章；行序等于路由优先级，无路由 tier 的订阅行排在最后且不可拖拽，无订阅对应的供应商行以灰字「供应商状态」标注；原供应商卡片所在的一列让给请求量趋势图；「⟲ 状态复位」迁入卡片标题栏，仍走无 body 的 `POST /api/reset`（#307）；
- fix(dashboard): 供应商行拖拽到列表外松开后卡死：行被 DOM 重排后丢失指针捕获，收尾事件不经过列表，被拖行停在半透明且列表不再刷新；改为重排后补捕获、收尾监听挂 `document`、拖拽中忽略第二个指针（#307）；
- fix(dashboard): 无用量数据时图表空态替换掉 canvas，第二次刷新起抛 TypeError、页面显示「刷新失败」：canvas 恒留在 DOM 中，空态只隐藏它（#307）；
- feat(dashboard): 拖拽手柄改为可聚焦按钮，Tab 聚焦后按 ↑ / ↓ 调整优先级，焦点留在原行；供应商行头像首字母与订阅行撞字母时取前两个字母（copilot → Co）（#307）；
- docs(dashboard): README 首图更新为合并后的 Dashboard Overview 并改为绝对地址（PyPI 项目页上也能显示）；`docs/guide/dashboard.md` 新增「订阅状态」小节，`docs/arch/subscription-status.md` 新增「卡片行模型」，`docs/guide/api-reference.md` 补 `GET /api/dashboard/subscriptions`（#307、#309）。

## [v0.6.4](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.4) - 2026-11-16

> 热修复：订阅状态面板 Antigravity 行回归。

- fix(subscription-status): 修复 **Antigravity 订阅状态永远显示「未启用」**——config resolver 会为未显式配置的用户合成 `enabled=False` 的默认 antigravity 条目，v0.6.3 的「显式禁用即不查」门把该合成条目误判为用户显式禁用，token store 有 google 凭证也被挡死（仅用 IDE gateway 透传、vendor 未启用的主场景全部命中）；回退路径改按凭证可得性判定（token store google refresh_token 或 config 显式凭证即查），`entry.enabled` 只管路由参与不管订阅展示，zhipu 判定不受影响；真机复测 Antigravity 恢复 ok（Gemini weekly 25.6% / 5h 0.2%）（#304）；

## [v0.6.3](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.3) - 2026-11-16

> 本周期主轴：Dashboard Overview 新增「订阅状态」面板，聚合展示 Claude Code / GLM / Antigravity 三家订阅的档位与真实配额用量。

- feat(subscription-status): 新增 **Overview「🎫 订阅状态」面板 + `GET /api/dashboard/subscriptions`**——三家订阅档位与用量聚合（TTL 120s 缓存、per-vendor 错误隔离、错误同样入缓存防刷新风暴打未文档化端点）：**GLM** 用已配 api_key 主动查智谱官方监控端点（裸 key 鉴权、`data.level` 档位 + 5h/周窗已用百分比与重置时间，percentage/used_percent 双字段形态防御式解析）；**Antigravity** 用 OAuth token 主动查 `v1internal:loadCodeAssist`（档位 + cloudaicompanionProject，缓存 1h）+ `retrieveUserQuotaSummary`（Gemini / Claude+GPT 分组双窗口剩余比例），客户端指纹与上游 host 复用仓内权威常量（UA 门控必需，配额 host 尊重 `antigravity_gateway.base_url` 覆写），凭证 vendor 通道优先、config + token store 回退合成；**Claude Code** 走 unified ratelimit 响应头被动采集（`BaseVendor._on_upstream_response` 新钩子 + 进程级快照，透传链路零凭证零影响，档位不展示属已知边界）；未预期异常对齐 I2 canon（类型 + 堆栈帧），上游错误收敛短消息不携凭证；数值守门拒绝 NaN/Infinity（畸形值仅丢弃对应窗口不拖垮整家）；前端卡片复用既有 quota 徽章/进度条组件，上游字符串全量 escapeHtml（Node 行为测试含 XSS 用例）；真机实测三家真实数据，Claude 被动行待正式实例首个 CC 请求点亮（#301，经 review-once 两轮收敛 14 项 Findings 全修复、独立 fresh-context 复审无 Finding）；
- docs(antigravity-gateway): 纠偏通道③覆盖范围——桌面 2.32.1 模型流不经 `CLOUD_CODE_URL`，模型级统计指引收敛至通道②（#299）；

## [v0.6.2](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.2) - 2026-11-16

> 本周期主轴：新增 Antigravity IDE 客户端透传通道；Model Bind 下拉升级为内置 vendor 目录合成 + vendor.model 锁定；修复新会话标题永久缺失。

- feat(antigravity-gateway): 新增 **Antigravity IDE 客户端透传通道**——`/api/antigravity/**` catch-all 端点（默认启用，开箱即用），Antigravity 桌面端与 `agy` CLI 经未文档化 env hook `CLOUD_CODE_URL` 将模型流指向本 proxy，字节级透传至 Google Cloud Code `v1internal` 后端并旁路解析信封完成用量统计（`client_category='antigravity'`，vendor 标签 `antigravity-gateway`），认证由 IDE 自带、proxy 不保管凭据；新增 `AntigravityGatewayConfig`（`enabled` / `base_url` / `timeout_ms` / `connect_timeout_ms`，上游域名漂移可经 `ANTIGRAVITY_GATEWAY_BASE_URL` 覆写，优先级 env > YAML > 内置默认，空串视作未设置）；三条接入通道裁决矩阵与调研背景见 `docs/research/antigravity-client-feasibility.md`（#294）；
- feat(model-catalog): Model Bind 下拉从静态 `bindable_models` 清单升级为**内置 vendor 目录合成 + vendor.model 锁定**——新增 `vendors/model_catalog.py` 内置目录（anthropic claude 家族 10 档 / zhipu glm 家族 9 档 / minimax、kimi、doubao、xiaomi、alibaba 各家），app 构建时按激活 vendor 过滤后与 config 显式条目合成（按 model 去重、config 覆盖 label/tiers、`exclude` 剔除内置条目、空清单 = 整体关闭）；目录内 native 系模型自动合成 `pattern=target` identity 映射规则（用户显式规则已覆盖的模型跳过），免疫 default 静默改写与跨 vendor 透传 400；绑定语义为 vendor.model 直接锁定（executor 严格链 `_pinned_tier_names` + `_try_gate_tier` 模型门控），锁定 vendor 全体不可用时请求显式失败；前端下拉按 vendor optgroup 分组，Config 页 bindable 编辑器加 Exclude 列（#296）；
- fix(session-title): 修复新会话标题永久缺失（Dashboard 显示「-」）——根因为 CC 会话首请求常为内部标题探测 prompt，被 `title_exempt_prefixes` 全层级豁免后提取为空、`session_meta` 行从未创建，纯 UPDATE 对缺失行静默 no-op；标题写者统一为单一 `set_session_title` 幂等 upsert（行缺失补建/空标题更新/已有标题不动），executor 以 written 门控 `_apply_title_based_policy`；内建 CC 标题探测识别（剥 `<session>` 壳与指令取内嵌真实首条输入，首个请求即刻产出业务标题），`title_exempt_prefixes` 默认清零（机制保留作逃生门）；顺带修复延迟补写从不触发 title_vendor_bindings、compat TTL 过期重判新会话时已删运行时绑定被复活（#295）；

## [v0.6.1](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.1) - 2026-11-16

> 本周期主轴：Dashboard Sessions 页「Vendor Bind」升级为「Model Bind」，支持对运行中的 Claude Code 会话在不打断任务执行的前提下切换实际所用模型（含跨系列）。经 7 轮独立 Review-Fix 循环收敛（16 项缺陷修复）。

- feat(session-model-bind): 新增**会话级模型绑定**——`SessionPolicy` 增可选 `model` 字段，绑定后该 Session 的后续请求体 `model` 统一改写（shadow copy，逐请求生效），在途请求按旧捕获值完成、下一请求即时按新值路由，任务执行零打断（隔离实例 + mock 上游实验 15/15 断言实证）；Dashboard「Vendor Bind」列整体替换为「Model Bind」（选项来自新配置 `session_policies.bindable_models` 清单，默认 claude 三档零额外配置；Default = 清除整条绑定，vendor-only 绑定以 `Default (vendor: …)` 标注可见）；跨系列原生模型名（如 `glm-5.3`）入清单需配套 identity `model_mapping` 规则，防 `ModelMapper` default 静默改写；CLI `session bind` 增 `--model`（与 `--vendor` 可组合）；`PUT /api/session-vendor` 增可选 `model`（清单外 400，清单为空时报错指向根因配置项），`GET` 回显 model、`/api/status` 增返 `bindable_models`；
- fix(session-policy): 修复**标题前缀自动绑定覆盖手动绑定**的既有缺陷——`_apply_title_based_policy` 遇已有运行时绑定即跳过（compat TTL 24h 过期导致长会话被重新判定为新会话时同样受保护）；仅绑模型（tiers 为空）时 resolver 继承链按「现有运行时绑定 > key 级配置备份 > category 配置」兑现「不改 vendor 顺序」承诺，PUT 响应回显继承后的生效 tiers/model；
- feat(model-mapper): `ModelMapper` 增 `map_with_reason`（exact / pattern / default），`BaseVendor` 新增 `map_model_with_reason` 扩展点（native 系与 antigravity 覆写真实命中原因）——会话模型漂移告警据此区分「配置内等价映射」（如 claude 档位名 → glm 档位名，不告警）与「default 回退改写 / 上游换名」（WARNING，缺规则场景附 identity 规则修复指引），默认配置主路径零告警噪声；
- fix(generations): **配置热切换（generation swap）迁移保留模型绑定**——`_migrate_bindings` 由只搬 vendors 扩为三元迁移（vendor 需仍在新链路、模型需仍在 `bindable_models` 清单，单侧失效降级保留另一侧），`reset_runtime` 对称提示整条移除 / vendor 侧降级 / 模型侧降级，文案不再预设绑定含模型；
- feat(config-ui): Config 页 Session Policies 分区交付 `bindable_models` 清单编辑（Label/Model/Tiers 三列 listBlock）与策略条目的 `Model` 覆盖字段（`policies.*.model` 空串清空归一为未设置，不再 422 卡死）；config ui_registry 覆盖门同步登记 5 个新叶子；
- docs: 新增 `arch/session-model-bind.md` 设计与实现锚点（数据流、配置、API/CLI、UI、风险边界、测试锚点）；`arch/config-reference.md` 补 §11 session_policies 节（含生命周期口径：重启回落配置态、热切换迁移保留）；`arch/vendors.md` 补 `map_model_with_reason` 方法契约；
- test: 补齐 30+ 守护用例——resolver 继承链与 model 语义、在途请求隔离（流式 / 非流式）、漂移告警三分支与负向控制、路由级 PUT/DELETE/GET 全分支、默认清单加载守护、CLI payload、热切换迁移计数、Config 页渲染契约；

## [v0.6.0](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.6.0) - 2026-11-14

> 本周期主轴：配置系统由 YAML 迁移至 `config.db` + Dashboard Config 页（含管理面安全加固）。以下条目按重要程度排列。

- feat(config): 运行时配置源迁移至 **`$CODING_PROXY_HOME/config.db`**（默认 `~/.coding-proxy/config.db`；sqlite3、0600、密钥 Fernet 加密、主密钥 `master.key`），`config.default.yaml` 退化为随包发布的默认值基线；新增 `config/{home,defaults,normalize,store,secrets,resolver,importer,service,ui_registry}.py` 核心层与 `coding-proxy config`（`path` / `export` / `import` / `set` / `reset` / `set-secret` / `token`）子命令；写入走 per-section revision 乐观并发（冲突 409），旧 `config/loader.py` 搜索链保留为导入参考实现与等价基准、运行时不再读取；
  - **升级迁移（一次性导入）**：首次 `start` 自动导入 `~/.coding-proxy/config.yaml`（或 `start -c FILE` 指定源），导入前跑旧 loader 等价校验（`ProxyConfig` 全等，不通过则以旧 YAML 只读运行、Config 页禁写）；源文件不改名不改写，marker 记 sha256；此后的拒启（strict）仅限 `start -c` 显式文件、旧搜索链候选（`./config.yaml` / `~/.coding-proxy/config.yaml`，含其中即导入源的情形）、或无导入源时的上述候选与已导入版本不一致，其余来源（如另行 `config import` 的自定义路径）仅提示；
  - **Breaking**：`./config.yaml` 不再被自动导入（防止第三方仓库目录下的文件被误当全局配置，首启存在时以专门话术拒启并指引 `start -c` / `config import`）；「`cp config.default.yaml config.yaml` 后编辑」的旧流程整体废弃；`-c` 语义由「常规启动配置源」变为「一次性迁移导入源」；
  - **密钥只写不读**：GET 仅返回 `{kind(stored/env/empty/default), env_var?, resolved, hint(尾 4 位), default_env?, recorded}`；写入用 op（`set` / `clear` / `default_env` / `env`，任意 env 绑定仅 CLI）；vendor 的 `base_url` / `token_url` 变化时自动清空未显式保留的密钥（防密钥发往新目标，仅限有存储记录且新目标非包内默认端点的密钥）；bootstrap 字段（`server` / `logging` / `database` / `auth` 路径类）HTTP 只读，仅 CLI `config set` 可改、需重启生效；
- feat(dashboard): 新增 **Config 页**在线编辑全部配置（Vendors / Tiers / Failover / Model Mapping / Pricing / Native API / Session Policies / System 分区，密钥三态控件，保存确认框列出将被重置的运行态与被清空的密钥，409 只重载冲突 section、422 行内定位且从不回显输入值）；保存经进程内 **generation swap** 热切换生效（新配置先 preflight 构建再原子切指针，旧 generation 等待 in-flight 请求排空后关闭，上限 600s，长流式请求不受影响），无需重启；存储的配置无效时以 degraded 模式启动（仅 Dashboard 与管理 API 可用，代理接口 503 并指引修复）；
- feat(security): 管理面安全加固——`/api/config*` 需 `X-Coding-Proxy-Admin` 请求头（token 存于 0600 `admin_token` 文件，`config token` 查看，常量时间比较，不接受 cookie/query）；新增纯 ASGI 安全中间件：L1 全局拒绝跨站浏览器请求（`Sec-Fetch-Site` / `Origin` 校验，同时堵住既有 `POST /api/reset`、`/api/reauth/*` 的 CSRF），L2 管理面 Host 白名单（回环地址 + 新 bootstrap 字段 `server.allowed_hosts`，防 DNS rebinding）；关闭 `/docs` / `/redoc`；非 dashboard 响应统一加 `CSP: sandbox` + `nosniff`；`uvicorn` 设 `proxy_headers=False`；修复 Dashboard 图表 tooltip 与 vendor name 的既有 XSS 汇点；
- security(config): 密钥泄露路径加固（I2：密钥明文不经 HTTP 响应 / 日志 / 异常离开进程）——`set` 写入边界拒绝含控制字符或非 Latin-1 字符的密钥值（422「密钥包含非法控制字符」，此类值会成为非法 HTTP header 并被异常消息携带）；`/v1/messages` 流式与非流式路径的未预期异常响应改为只含异常类型名（原 `f"{type}: {exc}"` 会把 httpx 拒绝的非法 header value（内嵌密钥明文）回显给未认证客户端）；executor / routes / TokenManager 的未预期异常日志改为「类型 + 堆栈帧」，不再记录 `str(exc)`；
- fix(config): `config_section` 行内数据不是有效 JSON（外部改动 / 文件损坏）时，`start` 映射为 `StoreCorruptError` 一行提示 + 退出码 2（原为裸 `JSONDecodeError` traceback）；`usage --db` 正确覆盖用量数据库路径（原被当作配置文件路径传入 `load_config`）；
- fix(dashboard): `/api/status` 的 `in_flight` 扣除发起查询的请求自身，空闲代理的保存确认框不再显示「进行中的请求：1 个」；离开 Config 页签时清除 URL 残留的 `section` 查询参数（避免复制分享的链接把他人带偏定位）；
- refactor(auth): `RuntimeReauthCoordinator` 类文档显式标注与 `server/generations.py` 的私有属性交接契约（`_providers` / `_states` / `_locks` 等 7 个属性，重命名 / 加 `__slots__` 需同步 `_relay_reauth` / `_finish_relay` / `_forward_tokens`）；
- docs: 用户文档面整体切换到 config.db 口径——重写 `arch/config-reference.md` 为「解析管线 + 存储 + 一次性导入」SSOT 口径（默认 ⊕ 覆盖 ⊕ 密钥注入 → `$tmpl` 展开），同步 `guide/{quickstart,cli-reference,dashboard,api-reference,monitoring}`（cli-reference 新增 `config` 子命令、api-reference 新增「配置管理端点」）、`user-guide`、`README` 与 `zh-CN` 镜像；修正 `circuit_breaker: None` 的语义描述（不启用熔断，兜底由 tiers 位置决定，而非「终端层」）；`GET /api/config` 的 secrets 状态补充 `default_env` / `recorded` 字段与 `kind=default` 态的描述；

## [v0.5.2](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.5.2) - 2026-09-10

- fix(quota-guard): `coding-proxy reset` / `POST /api/reset` 不再清空配额守卫的滑动窗口用量——根因是 `QuotaGuard.reset()` 把「状态机复位」与「用量计数清零」耦合在一个方法里（`_entries.clear()` + `_total = 0`），而窗口基线 `load_baseline()` 的唯一调用点在进程启动的 lifespan 钩子中、运行期不再回填，导致 Dashboard 的 `1d配额 45%` 徽章复位后永久停在 0%；现 `reset()` 只保留 `_transition_to(WITHIN_QUOTA)`（该方法本身已清 `_cap_error_active` 并还原探测间隔），CLI / API / Dashboard 三条路径经单一事实源同时修复。语义取舍为**如实**：用量确已超过 `token_budget × threshold_percent` 时守卫保持 `QUOTA_EXCEEDED`（不伪造用量数字），但仍清除上游 cap 错误卡死标志并把被 `Retry-After` 拉长的探测间隔还原为默认值——刻意不走 WITHIN_QUOTA → QUOTA_EXCEEDED 回环，因为 `_transition_to(EXCEEDED)` 会把 `_last_probe` 刷成当前时刻，令探测恢复凭空推迟一个 probe_interval，反复复位即可饿死探测（PR 评审发现的回归，补 2 条用例锁定）；文档口径（`cli-reference.md` / `api-reference.md`）同步补明「仅复位状态、不清用量」；
- feat(dashboard): Overview 页「供应商状态」卡片标题栏右侧新增 **⟲ 状态复位** 按钮，一键把处于熔断 / 限流等异常态的供应商复位为可正常访问——调用无 body 的 `POST /api/reset`，因此**不触发重排序、不改动供应商优先级**，配合上述配额修复亦**不清空额度用量**；新增 `.btn-card-action` 卡片标题栏控件通用类（复用 `.card-title` 既有的 `justify-content: space-between`，零布局 CSS 改动）并纳入 `:focus-visible` 焦点环列表；交互沿用 `persistTierOrder` 的 in-flight 防并发范式与 `copyFromParent` 的瞬时反馈范式（复位中… → ✓ 已复位 / ✗ 失败，1.5s 还原），成功后定向重渲染供应商列表而不必等 10 分钟轮询；定向刷新 `/api/status` 失败时单独吞掉、不误报「✗ 失败」诱导重复点击（复位已生效，刷新失败仅影响展示）（实机验证）；
- fix(dashboard): 修复「限速中」徽章从未渲染的问题——前端读 `rlInfo.limited`，而后端 `VendorTier.get_rate_limit_info()` 产出的键是 `is_rate_limited`，键名不匹配使 Rate Limit 异常态在 UI 上完全不可观测；补前端守卫测试锁定键名；

> [!NOTE]
> 本版为 v0.5.2 周期（v0.5.2a1–a8）的正式收口版，完整变更见上方各 alpha 段落；以下条目为 v0.5.2a8 之后的增量（#279）。

## [v0.5.2a8](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.5.2a8) - 2026-07-06

- fix(vendor-logging): 修复流式 4xx/5xx 错误日志中文乱码——根因是 `logger.warning("...body=%s...", error_body[:500])` 对 `bytes` 走 `repr()`，非 ASCII 的 UTF-8 字节被转义为 `\xe6\x82\xa8` 之类不可读序列（上游限流/鉴权等中文错误信息无法辨认）；新增 `decode_error_body(raw, limit=500)` 工具（`errors="replace"` 容错解码、先整体解码再按字符截断以避免在多字节 UTF-8 边界切断产生二次乱码，`limit` 语义为字符数），`base.py` / `copilot.py` / `antigravity.py` 三处流式错误日志统一收敛，并经 `model/__init__` 与 `vendors/base` 导出复用 (#278)；
- fix(vendor-antigravity): 流式 scope 检测改用完整解码 body，与日志展示的 500 字符截断解耦——此前 `decode_error_body` 截断后的文本被同时喂给 `_mark_scope_error_if_needed` 子串检测，当 `ACCESS_TOKEN_SCOPE_INSUFFICIENT` 标记位于第 500 字符之后时会被截断丢弃，token 不再标记 `needs_reauth` 而持续以 scope 不足的凭证重试；现检测改用 `error_body.decode("utf-8", errors="replace")` 完整文本、日志展示仍用 500 截断，恢复与非流式路径（`send_message` 传完整 `response.text`）的行为一致性；补回归测试（构造标记位于 500 字符之后的 403 错误体，断言检测仍触发，旧截断实现下该用例失败）(#278)；

## [v0.5.2a7](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.5.2a7) - 2026-07-04

- style(dashboard): Overview 页 6 张 KPI 卡片（今日请求数 / Token 总量 / 输出 Token / 费用估算 / 故障转移 / 平均延迟）固定单行不折行——`.kpi-grid` 由 `repeat(auto-fit, minmax(200px, 1fr))`（视口 < ~1289px 即减列换行）改为 `repeat(6, minmax(0, 1fr))`，`minmax(0,…)` 覆盖 grid 默认 `min-width:auto` 杜绝内容撑列引发的横向溢出，桌面/笔记本/平板横屏（≥1024px）恒定 6 列单行；`gap` 由 off-grid 的 `5px` 归一为 `--gap-section`（12px）；`.kpi-value` 采用 `clamp(20px, 2.2vw, 32px)` 平滑缩放使中宽度不裁剪数值，费用卡 `#kpi-cost-today` 允许在 `" + "` 处换行使双币种始终完整可见；新增 ≤1023px→3 列、≤480px→2 列 优雅降级，`header` 补 `flex-wrap` 修复窄屏横向溢出（Playwright 8 档宽度实测：1440/1280/1024px 均 6 列单行、无横向滚动、无数值裁剪）(#276)；
- a11y(dashboard): 为 `.range-btn` / `.btn-refresh` / `.page-btn` / `.copy-btn` 补 `:focus-visible` 键盘焦点环，统一交互元素键盘可达性；新增 `@media (prefers-reduced-motion: reduce)` 降级 `fadeInUp` 动画与 hover 过渡，照顾前庭敏感用户 (#276)；
- fix(dashboard): 补定义 `--bg-secondary` / `--text-muted` 两个此前**未定义**的 CSS 变量（消除 `.mc-model-row` / `.mc-empty` 背景与文字色回退瑕疵）；Google Fonts 补载 JetBrains Mono `700` 字重，修正 `.kpi-value` 合成粗体渲染 (#276)；
- docs(readme): 页脚补充作者主页（ThreeFish-AI）与 Apache License 2.0 开源协议超链接；

## [v0.5.2a6](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.5.2a6) - 2026-07-04

- style(branding): 品牌图标（logo/favicon）迭代至「通透青绿圆环 + Tabler prompt `>_` 笔划」（方案 d05）：全透明底 + 青绿渐变（`#22d3ee` → `#2dd4bf`）细圆环（stroke 0.5，仅原 1/3、通透若隐）+ 饱和青绿渐变 `>_`（stroke 2.5），极细环与饱和笔划形成权重对比、`>_` 为视觉主角，青绿承载终端/代码语义；基础笔划改用 Tabler prompt（chevron `M5 7l5 5l-5 5` + 下划线 `M13 17l6 0`，下划线长 6 单位、不会小尺寸点化）；渐变改 `gradientUnits="userSpaceOnUse"` 绝对坐标，修复纯水平下划线（包围盒高度 0）在默认 objectBoundingBox 渐变下不着色而「消失」的问题；`_LOGO_DEFS` / `_PROMPT_PATHS` 单一事实源统一供 SVG favicon、ICO 回退（省略 0.5px 细环、保留饱和笔划）与页面 logo 消费；`.logo` 容器改全透明、SVG 内嵌圆环 + 青绿 drop-shadow 辉光（实机验证）(#274)；
- style(branding): 品牌图标醒目度前置优化（同主题演进过程，已并入本版）：容器由「淡色磨砂卡片」改为「玻璃雾卡」（半透明白 + hairline 描边环）与深色毛玻璃 header 语言统一、消除「亮白贴片」压制感，`>_` 笔划加粗 stroke-width 2→2.5 并撑开间距避免粘连、防止下划线小尺寸退化为圆点 (#274)；

## [v0.5.2a5](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.5.2a5) - 2026-07-04

- fix(dashboard): 供应商队列拖拽由原生 HTML5 DnD 改为 Pointer Events 实现，修复 v0.5.2a4 引入的拖拽排序功能在浏览器中无法拖动的问题；引入 4px 拖拽阈值、乐观实时重排与指针捕获机制，同步支持触屏设备；拖拽完成后顺序立即影响 cc 运行时供应商优先级调度（实机验证）；为 `/dashboard` 响应增加 `Cache-Control: no-cache`，防止浏览器缓存旧内联脚本；补齐前端守卫测试断言 (#271)；
- style(branding): 重设计 logo/favicon 为 `#f5f6fb` 淡色磨砂卡片 + 品牌渐变（`#667eea` → `#764ba2`）`>_` 笔划 + 半透明细描边环，轮廓成为视觉主角、小尺寸下更清晰（Linear/Vercel 风）；抽取 `_LOGO_DEFS` 作为品牌渐变 `<defs>` 单一事实源，统一供 SVG favicon、ICO 回退与页面 logo 消费 (#272)；

## [v0.5.2a4](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.5.2a4) - 2026-07-03

- feat(dashboard): 供应商状态模块支持拖拽调整供应商优先级，新增纯重排序端点 `PUT /api/tier-order`（复用 `router.reorder_tiers`，不重置熔断器/配额守卫/rate limit），拖拽后配额与用量统计保持当日值不变；与 `reset -v` 同源、运行时内存生效，失败自动回滚至服务端真实顺序 (#269)；
- feat(session): 扩充标题豁免前缀，新增 `[Session]` 过滤注入式 Prompt 候选；
- chore(pricing): 更新智谱 GLM-5.2 模型定价配置；

## [v0.5.2a3](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.5.2a3) - 2026-07-02

- fix(session): 标题豁免前缀扩展至全层级兜底标题，修复 `[Session] <model>` 等 Level 4 合成标题无法豁免（原 `title_exempt_prefixes` 仅 Level 1 生效）；改为在 `_extract_session_title` 编排层对 L1/L2/L3/L4 候选统一拦截，命中回退、全豁免返回空串待后续真实输入回填，默认行为零影响 (#267)；

## [v0.5.2a2](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.5.2a2) - 2026-07-02

- feat(session): 新增 Session 标题豁免前缀配置 `title_exempt_prefixes`，过滤注入式 Prompt（典型如 "Write the title in the language the user wrote in..."）被误用为 Session 标题；首条 user 输入经噪声剥离后命中豁免前缀则跳过、继续向后查找 title 候选，Level 2/3/4 回退不受影响 (#265)；

## [v0.5.2a1](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.5.2a1) - 2026-06-30

- fix(zhipu): 将 429/529 兜底退避抖动从 Full Jitter 改为 Equal Jitter（`[0, ceiling]` → `[ceiling/2, ceiling]`），修复 529 过载重试延迟非单调（实测 418.8→1857.7→961.6→3769.7ms）问题，重试延迟呈单调非递减指数形态；429 与 529 共用退避路径同步受益，server `retry-after` 优先级不变 (#263)；
- feat(dashboard): Model Calling 实时监控扩展至全 vendor / 全 model（仅 CC 场景），其他 vendor 在 monitor 模式下仅计数不限流，Zhipu 保留 limited 模式 + FIFO 排队；
- feat(concurrency): 新增 `peak_pending_recent` 最近 10s 排队峰值追踪，瞬时排队释放后前端仍可见"曾排队 N" 余晖徽章；
- perf(dashboard): Model Calling 轮询间隔由 5000ms 缩短至 1500ms，提升瞬时排队可观测性；
- refactor(vendors): `ModelConcurrencyLimiter` 重构为 `ModelConcurrencyController`，统一 monitor / limited 双模式抽象（保留旧名别名）；并发控制由 vendor 内部迁移至 executor 层 `track_in_flight` 包裹，行为对所有 vendor 一致；

> [!NOTE]
> 本版另补记 v0.5.1 Release Note 遗漏的 4 项并发与监控改动（feat/perf/refactor，代码已随 v0.5.1 上线，文档此前未记录）。

## [v0.5.0](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.5.0) - 2026-05-27

> [!IMPORTANT]
>
> **🚀 Model Calling 实时状态！**
>
> 模型并发与排队深度一目了然，运行时动态调整每个模型并行度，预防 vendor 侧的 429 幺蛾子。

![model-calling](assets/model-calling-v0.5.0.png)

### ✨ 核心亮点

- feat(concurrency): 新增 Model Calling 实时状态模块，可视化每模型并发与排队深度，支持运行时动态修改每模型并行度 (#250) (#251)
- feat(zhipu): 新增每模型并发限制，默认 3 个并行请求 FIFO 排队 (#248)
- feat(zhipu): 为 429 Rate Limit 添加指数退避重试挽回机制 (#242)

### 🔧 更多特性

- fix(antigravity): 修复 v1internal 模式检测逻辑并新增 E2E 测试; (#234)
- fix(routes): 修复 count_tokens 路由对 target_vendor.name 的错误属性访问; (#235)
- fix(vendor-channels): 修复 zhipu→anthropic 通道 tool_use/tool_result 配对漏洞; (#236)
- fix(native-api): 修复 Gemini :verb 路径中 %3A URL 编码导致上游 400 的兼容问题; (#237)
- fix(zhipu): 诊断首选 tier 语义拒绝降级问题，增强可观测性并提取跨供应商清洗共享函数 (#243)

## [v0.4.0](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.4.0) — 2026-05-01

> [!IMPORTANT]
>
> **🚀 Session 级专属路由策略！**
>
> 给每个 Session 指定专属的 vendor，动态调节不同 vendors 间的 LLM 流量。

![session](assets/session-v0.4.0.png)

### ✨ 核心亮点

- feat(session-policy): 新增 Session 级专属路由策略 (#219)
- feat(dashboard): 新增会话活动面板 (#222)

### 🔧 更多特性

- refactor(logging): 移除已被 ModelCall 汇总行覆盖的冗余 DEBUG 日志 (#203)
- style(dashboard): 加宽图表 tooltip 令模型名称与用量值单行显示 (#211)
- fix(usage-parser): 补充 OpenAI/Gemini SSE 流式分支的 model_served 提取 (#214)
- fix(usage-parser): 兼容 SSE chunk 中 usage 字段为 null 的极端格式 (#212)

## [v0.3.0](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.3.0) — 2026-04-20

> [!IMPORTANT]
>
> **🚀 OpenAI、Anthropic、Gemini 原生 API 进驻 Coding Proxy！**
>
> 服务对象不在局限 Claude Code，凡兼容 OpenAI、Anthropic、Gemini 三巨头 API 协议的客户端，出口 LLM 流量可统一收敛到 Coding Proxy。

### ✨ 核心亮点

- feat(native-api): 新增 `/api/{openai,gemini,anthropic}/**` 原生 LLM API 全量 catch-all 透传通道；
- feat(dashboard): 新增实时 Web Dashboard 页面，聚合展示流量与用量统计;
- feat(usage): `usage` 区分 Claude Code 场景（`'cc'`）与原生 API 场景（`'api'`）；
- refactor(vendor-channels): 将供应商转换通道从目标专属重构为源→目标绑定模型;
- docs(user-guide): 补充 POST /v1/messages 完整 API 参考文档;

### 🔧 更多特性

- feat(server): 默认监听端口 `8046` → `3392`，规范化 [Negentropy](https://github.com/ThreeFish-AI/negentropy) 体系端口；

## [v0.2.3](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.2.3) — 2026-04-16

- feat(dashboard): 新增实时 Web Dashboard 页面，聚合展示流量与用量统计;
- docs(user-guide): 补充 POST /v1/messages 完整 API 参考文档;
- fix(request-normalizer): misplaced tool_result 从剥离改为重定位，修复跨供应商降级后 Anthropic 恢复失败;

## [v0.2.2](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.2.2) — 2026-04-13

- feat(reset): CLI reset 命令新增 -v/--vendor 参数，支持运行时 N-tier 链路重排序（逗号分隔的 vendor 列表）;
- fix(logging): 修复 uvicorn.error 日志在文件中重复打印的问题;

## [v0.2.1](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.2.1) — 2026-04-11

- feat(logging): 实现日志双写（控制台 + 本地文件），日志文件支持 5MB 自动轮转及 gzip 压缩备份；ModelCall 日志降级为 DEBUG 级别；
- feat(circuit-breaker): 补全熔断器状态转换日志的 vendor 上下文信息;

## [v0.2.0](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.2.0) — 2026-04-09

> [!IMPORTANT]
>
> **🚀 供应商大扩军 × 用量仪表盘全面进化，双线暴击！**
>
> 卡在一家供应商的限额天花板下抬不起头？现在你手握 **九条命**——新增 MiniMax、小米 MiMo、阿里千问、Kimi、豆包五路援军，全部原生讲 Anthropic 话，无缝接入 N-tier。 Token 烧到哪儿心里没数？新版 `usage` 命令解锁日/周/月/全量四档视角，多供应商并排比，汇总行一行看全局。**备用仓更满，账单更透，从此宕机只是别人家的故事。**

### ✨ 核心亮点

- **5 家供应商集体入场**：MiniMax、小米 MiMo、阿里千问、Kimi、豆包（火山引擎）正式入编 N-tier。备用通道数量直接翻倍，不怕堵；
- **`usage` 命令全面升级**：从"只有天数"进化为**日 / 周 / 月 / 全量**四档时间维度（`-d 7` / `-w` / `-m` / `-t`）。支持多值过滤——`-v anthropic,kimi` 或 `--model claude-opus-4-6,glm-5.1` 用逗号隔开随便选。表格末行自动追加**汇总行**，请求总量、Token 总计、总成本、加权平均延迟四项一览无余。Token 花在哪家、烧了多少、谁最能扛——这张表给你答案；

### 🔧 更多特性

- **品牌横幅正式上线**：`proxy start` 启动时打印 Coding Proxy 专属 ASCII Banner 与版本号，告别冷冰冰的裸日志起手式；
- **529 过载纳入降级触发**：HTTP `529 overloaded_error` 正式加入故障转移白名单，Anthropic 喊"我堵了"时 Proxy 不再干等；
- **Zhipu 跨供应商级联故障根治**：`Internal Network Failure` 纳入 500 降级条件；`tool_result` 角色错位导致的下游级联崩溃彻底斩断，再也不因历史 message 的"历史遗留问题"把整条链拖下水；

## [v0.1.3](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.1.3) — 2026-04-07

> [!IMPORTANT]
>
> **🔥 跨供应商"身份危机" + 熔断器"装死"双杀！**
>
> Zhipu 的 thinking blocks 偷渡到 Anthropic 被当场识破 → 400 无限循环降级？斩了。429 限流后熔断器嘴上说"我没事"身体却已躺平？修了。两大隐蔽 Bug 一锅端，跨供应商丝滑切换从此告别"薛定谔的可用性"。

### ✨ 核心亮点

- **Thinking Blocks "安检门"**：Anthropic 对请求体 deepcopy 后，**精准剥离** assistant messages 中的 `thinking` / `redacted_thinking` blocks。Zhipu → Anthropic 迁移时历史思考签名不再越界，400 `invalid_request_error` 彻底根除，其他供应商零影响；
- **熔断器 Force-Open 闪电响应**：为 `record_failure()` 新增 `force_open` 参数——当检测到 429/403 携带 `retry_after_seconds`（即 Rate Limit 硬信号）时，**跳过累积阈值直接 OPEN**，状态展示与实际可用性分秒对齐；非 429 错误（5xx、超时等）保持原有累积行为不变。

## [v0.1.2](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.1.2) — 2026-04-06

> [!IMPORTANT]
>
> **🔓 count_tokens 终于不再"偏心" Anthropic 了！**
>
> 全面拥抱多供应商泛化透传。配合全局活跃 Vendor 状态追踪机制，智能跟随 Vendor 当前移位，熔断降级？无缝切换，零感知！

### ✨ 核心亮点

- **全局活跃 Vendor 状态追踪**：🧠 Router 新增活跃 Vendor 属性，Executor 在每次流式/非流式请求成功后自动写入当前活跃供应商名称。精准锁定"此刻谁在干活"，完美适配熔断降级等动态切换场景；

### 🔧 更多特性

- 🔧 **CI 三合一修复**：一次性根治 ruff lint 的 F821/F401 导入幽灵、formatter 行长规范对齐，CI 绿灯常亮！

## [v0.1.1](https://github.com/ThreeFish-AI/coding-proxy/releases/tag/v0.1.1) — 2026-04-05

> [!IMPORTANT]
>
> **🎉 coding-proxy MVP 惊艳登场！**
>
> 仅需配置一行环境变量，立刻为你的 Claude Code 接入“永不宕机”的多源智能引擎。主供应商打盹？毫秒级自动无缝切换备用通道，全天候护航你的编码心流，向打断大声说不！

### ✨ 核心亮点

- **N-tier 高可用接力**：随心编排供应商优先级；默认内置 `Claude → GitHub Copilot → Antigravity → GLM` 丝滑降级链路，天塌下来有 Proxy 顶着；
- **自愈式智能熔断**：微秒级状态机严防“雪崩效应”，搭配指数退避重试，一旦主干回血，静默自愈切回；
- **账单刺客克星**：极客专属的 SQLite 本地账本 + CLI 多维看板（按维度：日/模型/供应商），把 Token 消耗拆解到每一比特，精打细算不背锅；
- **OAuth2 丝滑接入**：原生集成 GitHub Device Flow 与 Google OAuth。告别干枯的断更密钥，令牌到期自动接力轮转，专注写码不分心；
- **多协议“同传专家”**：Anthropic 与 OpenAI / Gemini 协议底层双向无损翻译，鸡同鸭讲？在 proxy 层是不存在的；
- **模型指名道姓**：随需定制你的神级转发地图，`claude-opus-*` 秒变 `glm-5v-turbo`，指哪打哪，模型矩阵全由你做主；
- **全透明“隐身衣”**：FastAPI 强劲异步驱动，开箱即用。仅需覆盖注入 `ANTHROPIC_BASE_URL`，对上层应用百分百零侵入、零违和；
- **SSE 星际流水线**：彻底打破协议壁垒，流式连线跨体系无损透传，体验每一颗 Token 如丝般顺滑的输出快感；
- **双擎配额守卫**：“5小时滑动窗口 + 固化周配额”双重护城河。余额濒临红线？主动预警机制，断然拒绝突然“断奶”；

### 🔧 更多特性

- 💰 **细粒度计价引擎**：内置主流大模型实时公开保价，调用开销追踪精确至每分每厘，资本家也薅不到你一根毛；
- 🔄 **强迫症级重试流**：深度可配的指数退避策略（不仅是次数，还有倍率），将偶发性异常全部静默拦截在黑盒之中；
- 🧠 **Vendor 降级脑图**：内置多维度供应商能力全息映射，危机时刻全自动施行“损失最小”的兼容降级路线；
- ⏱️ **RateLimit 算命仪**：智能嗅探并解析 Rate Limit Headers，精准算准每一秒 CD 冷却，弹无虚发；
- 🛡️ **神秘 421 疫苗**：专治 GitHub Copilot 偶尔抽风的著名 `421 Misdirection` 顽疾，内置“即刻重试”自愈特效药；
- 🧹 **洁癖级优雅退出**：挥一挥衣袖不带走一片云彩，挂起、清理、落数据，进程结束得干干净净，像风一样自由；
