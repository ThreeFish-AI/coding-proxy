- 📖 **[用户操作指引 (User Guide)](../user-guide.md)** — 从安装、最小配置要求，到每一项配置字段的具体语义和常见排障指南。
- 🏗️ **[架构设计与工程方案 (Architecture Framework)](../framework.md)** — 详细解码底层设计模式（Template Method、Circuit Breaker、State Machine 等），面向想深入了解或贡献新供应商的开发者。

| 分类 | 文档 |
| :--- | :--- |
| 实操指引 | [快速开始](../guide/quickstart.md) · [供应商配置](../guide/vendors.md) · [CLI 参考](../guide/cli-reference.md) · [HTTP API](../guide/api-reference.md) · [Dashboard](../guide/dashboard.md) · [监控与排障](../guide/monitoring.md) |
| 架构 | [设计模式](../arch/design-patterns.md) · [请求路由](../arch/routing.md) · [供应商模块](../arch/vendors.md) · [协议转换](../arch/convert.md) · [配置字段参考](../arch/config-reference.md) · [Session Model Bind](../arch/session-model-bind.md) · [订阅状态](../arch/subscription-status.md) · [测试](../arch/testing.md) |
| 运维与设计 | [CI/CD](../ops/ci-cd.md) · [Config 页 UX](../design/config-tab-ux-batch1.md) · [架构图](../diagrams/) |

---

## 💡 为什么需要 coding-proxy？

当我们在使用 **Claude Code** 或其他依赖 Anthropic Messages API 的 AI 编程助手时，沉浸式的编程心流常常被以下问题无情打断：

- 🛑 **限流 (Rate Limiting)**：高频调用触发 `429 rate_limit_error`，被迫发呆等待。
- 💸 **配额耗尽 (Usage Cap)**：激烈的代码生成导致单日/当月额度耗尽，直接返回 `403` 错误。
- 🌋 **服务过载 (Overloaded)**：Anthropic 官方服务器高峰期宕机，甩回无情的 `503 overloaded_error`。

**coding-proxy** 便是为终结这些痛点而生。它作为一个**纯透明**的中间代理层，能让你的 Claude Code 具备毫秒级的”N-tier 链式降级容灾”能力。当主供应商不可用时，它能在**无需人工干预**、**无感知**的情况下，瞬间将请求平滑切换至下一个可用的智能后备方案（如 GitHub Copilot、Google Antigravity 乃至智谱 GLM）。

---

## 🌟 核心特性 (Core Features)

<div align="center">
    <img src="https://raw.githubusercontent.com/ThreeFish-AI/coding-proxy/master/assets/dashboard/overview.png" alt="coding-proxy Dashboard Overview">
</div>

- **⛓️ N-tier 链式故障转移 (Failover)**：自主降序序列，支持 Claude 官方 Plans，以及 GitHub Copilot、Google Antigravity、智谱、MiniMax、阿里千问、小米、Kimi、豆包等的 Coding Plan。。链路顺序可在 Dashboard、CLI（`reset -v`、`session bind`）或会话级策略里运行时调整
- **🛡️ 智能弹性与容灾守卫**：每个供应商节点独立配备 **熔断器 (Circuit Breaker)** 与 **配额守卫 (Quota Guard)**，防雪崩、主动避险。
- **👻 透明无感代理机制**：对客户端 **100% 透明**！无需修改任何代码，仅需一行配置覆盖 `ANTHROPIC_BASE_URL` 即可接入。
- **🔄 跨模型与全格式转换**：原生支持 Anthropic ←→ Gemini、Anthropic ←→ OpenAI 的请求与流式响应（SSE）双向转换，并支持自动/自助映射模型名称（如 `claude-*` 至 `glm-*`）；另有面向 Antigravity 客户端的原生 Gemini 协议透传网关。跨供应商切换时会话亲和与 tool_call 映射保持不变。
- **📊 极致可观测性 (Observability)**：内置基于 `SQLite WAL` 的本地监控追踪，CLI 提供一键输出详细的 Token 用量统计面板（`coding-proxy usage`）。
- **⚡ 超轻量单机部署**：全异步架构 (`FastAPI` + `httpx`)，无需依赖 Redis、消息队列等外部组件，对开发者机器无额外负担。

---

## 🚀 快速上手 (Quick Start)

### 1. 环境准备

确保您的计算机上已安装 **Python 3.12+** 以及包管理神器 **`uv`**（强烈推荐，人生苦短，远离缓慢的包管理工具）。

### 2. 闪电安装

```bash
uv tool install coding-proxy
```

（源码运行：在仓库内 `uv sync`，下文命令加 `uv run` 前缀。）

### 3. 点火启动

```bash
## （可选）推荐启用智谱 GLM，使用环境变量防御性地注入密钥
# export ZHIPU_API_KEY="your-api-key-here"
## 也可把密钥加密写入配置存储（值不回显）
# echo -n "sk-..." | coding-proxy config set-secret vendors.zhipu.api_key --stdin

# 以存储的配置启动 coding-proxy
# 运行时配置存于 ~/.coding-proxy/config.db（SQLite，密钥加密）；
# 经 Dashboard → Config 页或 `coding-proxy config` 命令在线修改，无需编辑 YAML。
# 旧版 ~/.coding-proxy/config.yaml 会在首次启动时自动一次性导入。
coding-proxy start

## 参数 `-c` 指定旧 YAML 作为一次性迁移导入源
# coding-proxy start -c ./coding-proxy.yaml

# INFO:     Started server process [1403]
# INFO:     Waiting for application startup.
# ...
# INFO:     coding-proxy started: host=127.0.0.1 port=3392
# INFO:     Application startup complete.
# INFO:     Uvicorn running on http://127.0.0.1:3392 (Press CTRL+C to quit)
```

### 4. 一键接入 Claude Code

打开一个新的终端标签页，启动 Claude Code 前将流量指向 coding-proxy：

```bash
export ANTHROPIC_BASE_URL=http://127.0.0.1:3392

# 享受如丝般顺滑、永不断连的编程心流：
claude
```

### 4.1 接入 PI

PI 没有 env 重定向入口，内置的 `anthropic` provider 必须指向代理。打开 **Dashboard → Config → Clients → PI → 「写入 models.json」** 一键合并写入 `~/.pi/agent/models.json`（也可以自己粘贴）：

```bash
export CODING_PROXY_TOKEN="coding-proxy"   # PI 要求 apiKey 非空，代理不校验该值
```

```json
{
  "providers": {
    "anthropic": {
      "baseUrl": "http://127.0.0.1:3392",
      "apiKey": "$CODING_PROXY_TOKEN",
      "compat": { "sendSessionAffinityHeaders": true, "sessionAffinityFormat": "openrouter" }
    }
  }
}
```

之前在 PI 里对 Anthropic 执行过 `/login` 的，先 `/logout anthropic`（`auth.json` 优先级更高）。Claude Code 与 PI 共用同一条供应商链：模型映射、故障转移、Model Bind 与用量/费用统计对两者一视同仁，用 `coding-proxy status`（熔断器 / 配额状态）和 `coding-proxy usage`（按客户端 / 供应商 / 模型的 Token 开销）核对。

### 5. 打开监控看板

想实时观测 Token 消耗、延迟以及各层熔断状态？在浏览器中打开：

```bash
open http://127.0.0.1:3392/dashboard
```

**Config** 页签支持在线编辑全部配置（vendors、tiers 链序、故障转移、模型映射、定价、native_api、会话策略、Antigravity 网关、客户端接入、系统），保存即热切换生效、无需重启；首次进入用 `coding-proxy config token` 输出的 admin token 解锁。

| Config 页 | Sessions | Model Calling |
|:---:|:---:|:---:|
| ![Config 页](../../assets/dashboard/config-tab.png) | ![Sessions](../../assets/session-v0.4.0.png) | ![Model Calling](../../assets/model-calling-v0.5.0.png) |


---

## 🛠️ CLI 控制台指南

`coding-proxy` 附带了强大的 CLI 工具套件，帮助您全面掌控代理状态。

| Command  | Description | Example Usage |
| :------- | :---------- | :------------ |
| `start`  | **启动代理服务器**。`-p` / `-h` 指定端口与监听地址；`-c` 指定旧 YAML 作为一次性迁移导入源。 | `coding-proxy start -p 8080` |
| `config` | **管理配置存储**（`~/.coding-proxy/config.db`）。子命令：`set`、`reset`、`set-secret`（加密写入；`--stdin`、`--env`、`--clear`、`--default-env`）、`import` / `export`（YAML，密钥脱敏）、`path`、`token`（Dashboard admin token）。 | `coding-proxy config set vendors.zhipu.timeout_ms 60000` |
| `auth`   | **管理 OAuth 登录凭证**。子命令：`login`（浏览器 OAuth；`-p github` 对应 Copilot、`-p google` 对应 Antigravity，省略则两者都登）、`status`、`reauth`、`logout`。 | `coding-proxy auth login -p github` |
| `status` | **查看代理健康状态**。展示各层级熔断器（OPEN/CLOSED）与配额状态。 | `coding-proxy status` |
| `session`| **会话级路由覆盖**。`bind` 为指定会话钉住 vendor 优先级（可选会话级模型），`unbind` 解除，`list` 查看全部绑定；与 Dashboard 的 Model Bind 列是同一份数据。 | `coding-proxy session bind --help` |
| `usage`  | **Token 统计看板**。按天（`-d`）、周（`-w`）、月（`-m`）或全部历史（`-t`）统计 Token、故障转移与耗时，可按供应商（`-v`）或实际服务模型（`--model`）过滤。 | `coding-proxy usage -d 7 -v anthropic` |
| `reset`  | **强制一键重置**。重置所有熔断器和配额状态；加 `-v` 同时提升 / 重排 vendor 优先级，让已恢复的供应商优先被尝试。 | `coding-proxy reset -v zhipu` |

---

## 📐 架构全景图

当请求到达时，`RequestRouter` 会顺着 N-tier 树形层级，结合熔断与计算配额，决定发往哪一具体通道：

![N-tier 链式路由：一次 /v1/messages 请求怎么选 vendor](../diagrams/routing-n-tier/routing-n-tier.svg)

*详细架构设计与机制，请深入阅读 [framework.md](../framework.md)*

---

## 📚 详细文档地图

为了保障长期的项目可维护性，我们提供了循证工程级别 (Evidence-Based) 的详尽文档：

- 📖 **[用户操作指引 (User Guide)](../user-guide.md)** — 从安装、最小配置要求，到每一项配置字段的具体语义和常见排障指南。
- 🏗️ **[架构设计与工程方案 (Architecture Framework)](../framework.md)** — 详细解码底层设计模式（Template Method、Circuit Breaker、State Machine 等），适用于希望深入了解源码或贡献新供应商的开发者。

---

## 💡 开发灵感与致谢 (Inspiration & Acknowledgements)

本项目在工程化的探索和实践过程中，受到了一些前沿技术生态和设计的激励。特此感谢：

- 特别感谢 **[Claude Code](https://platform.claude.com/docs/en/intro)** 激发了我们不断打造更加极致无缝编程助手的发心。
- 感谢开源社区各类 **API Proxy** 项目在反向代理、高可用性设计（熔断机制/流式代理）及路由分发方面的宝贵探索经验，为 `coding-proxy` 的 N-Tier 弹性机制提供了坚实的理论启发。

---

<div align="center">
  <sub>Built with 🧠 and ❤️ by ThreeFish-AI </sub>
</div>
