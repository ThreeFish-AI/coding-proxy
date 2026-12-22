# coding-proxy 用户指引

<details>
<summary><strong>📑 目录（点击展开）</strong></summary>

- [coding-proxy 用户指引](#coding-proxy-用户指引)
  - [1. 简介](#1-简介)
    - [1.1 什么是 coding-proxy](#11-什么是-coding-proxy)
    - [1.2 工作原理](#12-工作原理)
    - [1.3 请求生命周期](#13-请求生命周期)
  - [2. 文档导航](#2-文档导航)
  - [3. 快速上手入门](#3-快速上手入门)
  - [4. 配置概览](#4-配置概览)
    - [4.1 配置存储与生效方式](#41-配置存储与生效方式)
    - [4.2 vendors — 供应商列表](#42-vendors--供应商列表)
    - [4.3 tiers — 降级链路优先级](#43-tiers--降级链路优先级)
    - [4.4 环境变量引用](#44-环境变量引用)
    - [4.5 auth — OAuth 登录配置](#45-auth--oauth-登录配置)
    - [4.6 server / database / logging](#46-server--database--logging)
    - [4.7 native_api — 原生 API 透传](#47-native_api--原生-api-透传)
    - [4.8 antigravity_gateway — Antigravity IDE 客户端透传](#48-antigravity_gateway--antigravity-ide-客户端透传)
  - [5. 日常操作速查](#5-日常操作速查)
  - [附录：术语对照表](#附录术语对照表)

</details>

## 1. 简介

### 1.1 什么是 coding-proxy

coding-proxy 是一个面向 Claude Code 的多**供应商(vendor)**智能代理服务。它在 Claude Code 和 API 供应商之间充当透明代理，具备以下核心能力：

- **N-tier 自动故障转移(failover)**：支持多层供应商链式降级（默认活跃链路：智谱 → Anthropic → Copilot；Antigravity 默认禁用），恢复后自动切回
- **9 种供应商支持**：Anthropic Claude、GitHub Copilot、Google Antigravity、智谱 GLM、MiniMax、阿里 Qwen、小米 MiMo、Kimi、豆包 Doubao
- **模型名称映射**：自动将 Claude 模型名转换为各供应商对应的实际模型名
- **格式双向转换**：自动转换 Anthropic ↔ Gemini 格式，支持非 Anthropic 兼容供应商
- **Token 用量追踪与定价统计**：记录每次请求的 Token 消耗、供应商选择、响应时间等指标；支持按 (vendor, model) 配置四维定价（$ / ¥）
- **弹性设施保护**：每层供应商独立配备熔断器(Circuit Breaker)、滑动窗口配额守卫(Quota Guard)（支持日级与周级双窗口）、Rate Limit 精确截止控制
- **OAuth 认证管理**：内置 GitHub Device Flow 与 Google OAuth 登录流程，支持运行时重认证与凭证自动刷新
- **Web 可视化看板**：内置 Dashboard 提供流量、用量、故障转移等指标的实时监控

### 1.2 工作原理

```mermaid
graph TD
    subgraph Client["客户端"]
        CC["Claude Code"]
    end

    subgraph Proxy["coding-proxy<br/>FastAPI 代理层"]
        Router["RequestRouter<br/>路由引擎"]
        Mapper["ModelMapper<br/>模型映射"]
    end

    subgraph Tiers["N-tier 降级链路"]
        direction LR
        T0["Tier 0: 智谱 GLM<br/><span style='color:#2ecc71'>中间层</span>"]
        T1["Tier 1: Anthropic<br/><span style='color:#f39c12'>中间层</span>"]
        T2["Tier 2: Copilot<br/><span style='color:#f39c12'>中间层</span>"]
        T3["Tier 3: Antigravity<br/><span style='color:#f39c12'>中间层</span>"]
    end

    CC -->|"POST /v1/messages"| Router
    Router --> Mapper
    Router --> T0
    T0 -->|"故障转移"| T1
    T1 -->|"故障转移"| T2
    T2 -->|"故障转移"| T3

    style Client fill:#2c3e50,color:#fff
    style Proxy fill:#3498db,color:#fff
    style T0 fill:#1a5276,color:#fff
    style T1 fill:#1a5276,color:#fff
    style T2 fill:#1a5276,color:#fff
    style T3 fill:#1a5276,color:#fff
```

正常情况下，coding-proxy 将请求透传到 **Tier 0（默认为智谱 GLM）**。当检测到限流、配额耗尽或服务过载等错误时，按优先级链自动降级到下一层供应商。每层独立配备熔断器和配额守卫——**未配置 `circuit_breaker` 的 vendor 不启用熔断**（是否作为兜底层由其在 tiers 链路中的位置决定）。供应商恢复后，代理会自动尝试切回更高优先级的层级。整个过程对用户透明。

> `tiers` 链路可通过配置自定义，不限于上图所示的 4 层。详见 [供应商配置 — tiers](./guide/vendors.md#4-tiers--降级链路优先级)。

### 1.3 请求生命周期

每个请求经过 **规范化 → 遍历 Tier 链 → 能力门控 → 三层恢复门控（Rate Limit / 熔断器 / 配额守卫）→ 发送请求 → 错误分类** 的完整链路。

> 详细的请求生命周期流程图参见 [架构文档 — 请求路由](./arch/routing.md)。

---

## 2. 文档导航

| 文档                                          | 说明                                                            |
| --------------------------------------------- | --------------------------------------------------------------- |
| **[快速开始](./guide/quickstart.md)**         | 环境要求、安装、最小配置、启动服务、Claude Code 集成            |
| **[供应商配置](./guide/vendors.md)**          | 全部 9 种供应商配置详情、模型映射、定价                         |
| **[CLI 命令参考](./guide/cli-reference.md)**  | start / status / usage / reset / auth / config 全部命令         |
| **[HTTP API 端点](./guide/api-reference.md)** | /v1/messages、health、status、reset、copilot、reauth、dashboard |
| **[Dashboard 看板](./guide/dashboard.md)**    | Web 可视化看板功能与操作                                        |
| **[监控·运维·排查](./guide/monitoring.md)**   | 日志、用量统计、性能调优、常见场景、故障排查                    |
| [配置字段参考](./arch/config-reference.md)    | 所有配置参数的完整字段定义（Single Source of Truth）            |
| [架构设计文档](./arch/design-patterns.md)     | 设计模式、熔断器状态机、配额守卫等架构细节                      |
| [供应商模块文档](./arch/vendors.md)           | Vendor 类层次结构与实现细节                                     |
| [请求路由文档](./arch/routing.md)             | 路由引擎工作原理                                                |

---

## 3. 快速上手入门

> 详细步骤参见 [快速开始](./guide/quickstart.md)。

```bash
# 1. 安装
uv sync

# 2. 配置（提供智谱 API Key，密钥会加密写入 config.db）
export ZHIPU_API_KEY="your-api-key-here"

# 3. 启动（首次启动自动一次性导入旧 YAML，如存在）
coding-proxy start

# 4. 配置 Claude Code
export ANTHROPIC_BASE_URL=http://127.0.0.1:3392

# 5. 验证
curl http://127.0.0.1:3392/health
```

---

## 4. 配置概览

### 4.1 配置存储与生效方式

运行时配置存放在 **`$CODING_PROXY_HOME/config.db`**（默认 `~/.coding-proxy/config.db`），包内 `config.default.yaml` 仅作默认值基线，无需也不应再编辑任何 YAML：

- **解析管线**：包内默认值 ⊕ config.db 中的用户覆盖（深度合并）⊕ 密钥注入 → `${VAR}` 模板展开 → `ProxyConfig` 校验。解析无副作用，`start` / `usage` / `auth` 共用。
- **在线修改**：Dashboard → **Config** 页（浏览器打开 `http://127.0.0.1:3392/dashboard`，首次进入用 `coding-proxy config token` 输出的 admin token 解锁）或 [`coding-proxy config`](./guide/cli-reference.md#9-coding-proxy-config) 命令；业务配置保存后**进程内热切换生效，无需重启**。
- **密钥**：各供应商 `api_key` / OAuth 凭据等只写不读，Fernet 加密落盘（主密钥 `master.key`，0600），展示仅尾 4 位；写入用 `config set-secret` 或 Config 页的密钥控件。
- **bootstrap 字段**（`server` / `logging` / `database` / `auth` 路径类）：Dashboard 只读展示，经 CLI `config set` 修改后需重启生效。
- **旧 YAML 迁移**：首次 `start` 自动一次性导入 `~/.coding-proxy/config.yaml`（或 `start -c FILE` 指定源）；`./config.yaml` 不会被自动导入。导入有等价校验（不通过则本次以旧 YAML 只读运行），源文件不改写；此后导入源本体（或 `start -c` 指定文件）被修改会触发启动拒绝并提示重新导入，其余来源仅提示。

### 4.2 vendors — 供应商列表

`vendors` 以列表形式定义所有供应商及其弹性设施。支持 9 种供应商类型：

| 类型          | 类别                | 默认状态         |
| ------------- | ------------------- | ---------------- |
| `anthropic`   | 直连 Anthropic      | 启用             |
| `copilot`     | 协议转换（GitHub）  | 启用（需 OAuth） |
| `antigravity` | 协议转换（Google）  | 禁用             |
| `zhipu`       | 原生 Anthropic 兼容 | 启用（Tier 0）   |
| `minimax`     | 原生 Anthropic 兼容 | 禁用             |
| `alibaba`     | 原生 Anthropic 兼容 | 禁用             |
| `xiaomi`      | 原生 Anthropic 兼容 | 禁用             |
| `kimi`        | 原生 Anthropic 兼容 | 禁用             |
| `doubao`      | 原生 Anthropic 兼容 | 禁用             |

> 各供应商的专属字段、弹性配置和模型映射详见 [供应商配置](./guide/vendors.md)。所有字段的完整定义参见 [配置字段参考](./arch/config-reference.md)。

### 4.3 tiers — 降级链路优先级

可选字段，显式指定故障转移时的供应商尝试顺序。默认值：

```yaml
tiers: ["zhipu", "anthropic", "copilot", "antigravity"]
```

> 详见 [供应商配置 — tiers](./guide/vendors.md#4-tiers--降级链路优先级)。

### 4.4 环境变量引用

配置中的密钥可绑定环境变量（包内默认值即采用该方式，如 `${ZHIPU_API_KEY}`），解析时展开；未定义变量展开为空串。绑定关系保存在 config.db 的密钥记录中：

```bash
# 使用包内默认绑定的变量（默认 vendors.zhipu.api_key → ${ZHIPU_API_KEY}）
export ZHIPU_API_KEY="your-api-key-here"

# 绑定任意环境变量（仅 CLI 可用，防 HTTP 读取进程任意 env）
coding-proxy config set-secret vendors.zhipu.api_key --env MY_ZHIPU_KEY
```

经 Dashboard / CLI 写入的普通字符串一律按字面量保存，不会被当作模板展开；`${VAR}` 模板只随包内默认值与旧 YAML 导入进入存储。

### 4.5 auth — OAuth 登录配置

```yaml
auth:
  token_store_path: "~/.coding-proxy/tokens.json"   # 默认派生自 $CODING_PROXY_HOME
  # github_client_id: "..."    # 可选，默认使用公开 ID
  # google_client_id: ""        # 可选，默认使用公开凭据
  # google_client_secret: ""    # 密钥字段，经 config set-secret 写入
```

> 完整字段定义参见 [配置字段参考 — AuthConfig](./arch/config-reference.md#34-authconfig)。

### 4.6 server / database / logging

bootstrap 字段（Dashboard 只读，经 `coding-proxy config set` 修改，重启生效）：

```yaml
server:
  host: "127.0.0.1"    # 设为 "0.0.0.0" 接受外部连接（配合 server.allowed_hosts 白名单）
  port: 3392
  allowed_hosts: []    # 管理面 Host 白名单，默认仅允许回环地址

database:
  path: "~/.coding-proxy/usage.db"    # 默认派生自 $CODING_PROXY_HOME

logging:
  level: "INFO"          # DEBUG / INFO / WARNING / ERROR
  # file: ".logs/coding-proxy.log"  # 输出到文件
  # max_bytes: 5242880        # 单文件 5 MB
  # backup_count: 5           # 保留 5 个备份
```

> 完整字段定义参见 [配置字段参考](./arch/config-reference.md#3-服务器配置)。

### 4.7 native_api — 原生 API 透传

`coding-proxy` 在 Claude Code 主链路 (`/v1/messages`) 之外，额外暴露 `/api/{openai,gemini,anthropic}/**` catch-all 透传通道，供直接调用 OpenAI / Gemini / Anthropic 官方 API 的客户端复用 proxy（认证头 `Authorization` / `x-api-key` / `?key=` 全部由客户端透传，proxy 不保管凭据）。

```yaml
native_api:
  openai:
    enabled: true                          # 默认开箱即用
    base_url: "https://api.openai.com"     # 或填入自选第三方代理
    timeout_ms: 300000
    connect_timeout_ms: 15000
  gemini:
    enabled: true
    base_url: "https://generativelanguage.googleapis.com"
  anthropic:
    enabled: true
    base_url: "https://api.anthropic.com"
```

**上游 `base_url` 三级优先级**（env > yaml > 内置默认）由 `NativeApiConfig._apply_env_overrides` `@model_validator(mode="after")` 统一注入，空串/纯空白视作未设置：

| 变量名 | 方向（谁 → 谁） | 典型值 | 备注 |
| --- | --- | --- | --- |
| `ANTHROPIC_BASE_URL` | client → proxy | `http://127.0.0.1:3392` | Claude Code 等客户端指向本 proxy |
| `NATIVE_OPENAI_BASE_URL` | proxy → upstream | `https://api.openai.com` 或自选代理 | 覆写 OpenAI 上游 |
| `NATIVE_GEMINI_BASE_URL` | proxy → upstream | `https://generativelanguage.googleapis.com` 或自选代理 | 覆写 Gemini 上游 |
| `NATIVE_ANTHROPIC_BASE_URL` | proxy → upstream | `https://api.anthropic.com` 或自选代理 | 覆写原生 Anthropic 上游 |

> `ANTHROPIC_BASE_URL` 与 `NATIVE_ANTHROPIC_BASE_URL` **方向正交**：前者是**客户端指向 proxy**（client → proxy），后者是 **proxy 指向上游**（proxy → upstream）。`NATIVE_` 前缀用于彻底切分两者语义。

**客户端用法示例**：

```bash
# 1. 将 OpenAI SDK base_url 指向本 proxy
export OPENAI_BASE_URL="http://127.0.0.1:3392/api/openai/v1"

# 2. 或直接 curl
curl http://127.0.0.1:3392/api/openai/v1/chat/completions \
  -H "Authorization: Bearer $OPENAI_API_KEY" \
  -d '{"model":"gpt-4o","messages":[{"role":"user","content":"ping"}]}'
```

如需禁用某家 provider，将对应 `enabled` 改为 `false` 即可。OpenAI 面另有 opt-in 开关 `native_api.openai.inject_include_usage`（默认 `false`）：开启后为 chat/completions 流式请求注入 `stream_options.include_usage=true`，使上游在末尾回发 usage chunk（部分客户端如 Antigravity enterprise gateway 不主动发送该字段，导致流式 tokens 记 0）。完整字段定义参见 [配置字段参考 — NativeApiConfig](./arch/config-reference.md#10-native_api--原生-api-透传配置)。

### 4.8 antigravity_gateway — Antigravity IDE 客户端透传

让本地 **Antigravity**（订阅账号登录态）经 `coding-proxy` 字节级透传至 Google Antigravity 服务端，获得本地代理与用量统计（dashboard 以 `Antigravity` 客户端类别区分，会话粒度取自请求信封内的 `Conversation ID`）：

```yaml
antigravity_gateway:
  enabled: true                                        # 默认开箱即用
  base_url: "https://daily-cloudcode-pa.googleapis.com"  # 上游随版本漂移过，可覆写
```

**会话标题**：Sessions 页的 Title 列取该会话首条用户请求 `<USER_REQUEST>` 壳内的原文，与 CC 会话同为用户首轮原文（空白折叠、上限 600 字，共用 `session_policies.title_exempt_prefixes` 豁免）。壳外的客户端注入内容（本地时间、模式与权限策略）不成题。三种已确认的形态也能成题：上下文压缩后才被代理看到的长会话，压缩块里保留了 `<INITIAL_USER_REQUEST>` 且其内文是壳时取壳内文；桌面版 sub-agent 轨迹的首条是父 agent 派发的任务正文（`<SYSTEM_MESSAGE>` 的 `[Message] … sender=<父会话> content=` 模板精确命中时）。其余无壳文本（系统提醒、未知 XML 块）不成题，这类会话保持「–」，代理以 DEBUG 记录原因码与 `requestType`。客户端自己生成的短标题不在 wire 上（`Conversation ID: …, Title: …` 只用于描述被引用的其它会话），代理不采。升级前已存在的会话在续聊时自动补写。

**接入（Antigravity 侧，按需选择）**：

```bash
# 方式 A：CLOUD_CODE_URL hook（桌面版 2.41.1 的模型调用与控制面都经 proxy，控制面落账 unknown/0 token 属预期；
#         2.32.1 等旧版只接管控制面，模型流直连 generativelanguage、不经 proxy）
export CLOUD_CODE_URL="http://127.0.0.1:3392/api/antigravity"

# 方式 B：agy CLI + Gemini API key（走 native_api 的 gemini 面；旧版桌面端拿不到模型级统计时的替代通道）
export GEMINI_API_KEY="..." GOOGLE_GEMINI_BASE_URL="http://127.0.0.1:3392/api/gemini"
```

注意事项：`CLOUD_CODE_URL` 为 Antigravity 未文档化 hook（由社区二进制逆向发现），Google 随时可能移除，旧版桌面端（如 2.32.1）的模型流不经该 hook（详见 [配置字段参考 — antigravity_gateway 覆盖范围](./arch/config-reference.md#12-antigravity_gateway--antigravity-客户端透传配置)），用旧版时模型与 token 级统计请用方式 B；上游域名随版本漂移（`cloudcode-pa` ↔ `daily-cloudcode-pa`），若 IDE 报 404/400 可设 `ANTIGRAVITY_GATEWAY_BASE_URL` 切换；Antigravity 订阅按 Premium Requests 配额计费而非 token 单价，dashboard 成本列默认为空属预期。完整字段定义参见 [配置字段参考 — antigravity_gateway](./arch/config-reference.md#12-antigravity_gateway--antigravity-客户端透传配置)；三条接入通道的完整对比参见 [Antigravity 客户端接入可行性调研](./research/antigravity-client-feasibility.md)。

---

## 5. 日常操作速查

| 操作           | 命令                                         |
| -------------- | -------------------------------------------- |
| 启动代理       | `coding-proxy start`                         |
| 查看状态       | `coding-proxy status`                        |
| 查看用量       | `coding-proxy usage`                         |
| 查看本周       | `coding-proxy usage -w 1`                    |
| 查看本月       | `coding-proxy usage -m 1`                    |
| 重置熔断器     | `coding-proxy reset`                         |
| 提升供应商     | `coding-proxy reset -v anthropic`            |
| GitHub 登录    | `coding-proxy auth login -p github`          |
| 重认证         | `coding-proxy auth reauth github`            |
| 查看凭证       | `coding-proxy auth status`                   |
| 修改配置       | `coding-proxy config set <path> <value>`     |
| 写入密钥       | `coding-proxy config set-secret <path> --stdin` |
| 导入旧 YAML    | `coding-proxy config import FILE`            |
| Dashboard      | 浏览器访问 `http://127.0.0.1:3392/dashboard` |
| Config 在线编辑 | Dashboard → Config 页（admin token 解锁）   |

> 完整命令选项参见 [CLI 命令参考](./guide/cli-reference.md)。

---

## 附录：术语对照表

| 术语                                                   | 说明                                                                 |
| ------------------------------------------------------ | -------------------------------------------------------------------- |
| **Vendor（供应商）**                                   | API 后端提供方，即 `vendors` 列表中的一个条目                        |
| **Tier（层级）**                                       | 一个 Vendor + 其关联弹性设施的路由单元                               |
| **Terminal Tier（终端层）**                            | tiers 链路中的最后一层，无论是否配置 `circuit_breaker` 都作为兜底接受请求 |
| **故障转移（Failover）**                               | 当前供应商不可用时自动切换到下一优先级供应商                         |
| **熔断器（Circuit Breaker）**                          | 连续失败达到阈值后暂时切断对该供应商的请求                           |
| **配额守卫（Quota Guard）**                            | 基于滑动窗口的 Token 用量预算管理，超限时跳过该供应商                |
| **Rate Limit**                                         | 基于上游响应头的精确速率限制控制                                     |
| **模型映射（Model Mapping）**                          | 将 Claude 模型名自动转换为各供应商实际模型名                         |
| **原生 Anthropic 兼容（Native Anthropic Compatible）** | 提供 Anthropic 兼容端点的供应商，仅需 `api_key` + `base_url`         |
