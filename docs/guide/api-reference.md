# HTTP API 端点

<details>
<summary><strong>📑 目录（点击展开）</strong></summary>

- [HTTP API 端点](#http-api-端点)
  - [1. HEAD / 和 GET /](#1-head--和-get-)
  - [2. POST /v1/messages](#2-post-v1messages)
    - [2.1 请求格式](#21-请求格式)
    - [2.2 非流式响应](#22-非流式响应)
    - [2.3 流式响应（SSE）](#23-流式响应sse)
    - [2.4 错误响应](#24-错误响应)
    - [2.5 请求规范化行为](#25-请求规范化行为)
  - [3. POST /v1/messages/count\_tokens](#3-post-v1messagescount_tokens)
  - [4. GET /health](#4-get-health)
  - [5. GET /api/status](#5-get-apistatus)
  - [6. POST /api/reset](#6-post-apireset)
  - [6.1 PUT /api/tier-order](#61-put-apitier-order)
  - [6.2 PUT /api/concurrency](#62-put-apiconcurrency)
  - [6.3 Session-Vendor 绑定](#63-session-vendor-绑定)
  - [7. GET /api/copilot/diagnostics](#7-get-apicopilotdiagnostics)
  - [8. GET /api/copilot/models](#8-get-apicopilotmodels)
  - [9. GET /api/reauth/status](#9-get-apireauthstatus)
  - [10. POST /api/reauth/{provider}](#10-post-apireauthprovider)
  - [11. 配置管理端点](#11-配置管理端点)
    - [11.1 GET /api/config](#111-get-apiconfig)
    - [11.2 PUT /api/config](#112-put-apiconfig)
    - [11.3 变更历史与回滚](#113-变更历史与回滚)
  - [12. Dashboard 端点](#12-dashboard-端点)
    - [12.1 GET /dashboard](#121-get-dashboard)
    - [12.2 GET /api/dashboard/summary](#122-get-apidashboardsummary)
    - [12.3 GET /api/dashboard/timeline](#123-get-apidashboardtimeline)
    - [12.4 GET /api/dashboard/subscriptions](#124-get-apidashboardsubscriptions)
  - [13. 原生 API 透传端点](#13-原生-api-透传端点)
  - [14. Antigravity 客户端透传端点](#14-antigravity-客户端透传端点)
  - [15. Dashboard Clients 接入 API](#15-dashboard-clients-接入-api)
    - [15.1 GET /api/dashboard/clients](#151-get-apidashboardclients)
    - [15.2 POST /api/dashboard/clients/{category}/setup](#152-post-apidashboardclientscategorysetup)

</details>

### 管理面访问策略

管理面 = Dashboard、静态资源与非透传的 `/api/*`。本机（loopback）访问沿用旧行为：只有 `/api/config*` 要求 `X-Coding-Proxy-Admin`。**远程**访问（请求 Host 或连接对端不是 loopback / 本机 IP，含反向代理）按 [`server.remote_admin`](../arch/config-reference.md) 处置（#287）：

- `deny`（默认）：管理面一律 403，`0.0.0.0` 部署只暴露代理接口（`/v1/*` 与原生 / Antigravity 透传不受影响）；
- `token`：非透传 `/api/*` 须带有效 `X-Coding-Proxy-Admin`（401 否则）；Dashboard 页面与静态资源照常可达，前端把启动横幅链接里 `#admin=` 片段带入的 token 附在请求头。反向代理须保留原始 Host（改写为 loopback 的部署无法区分远程与本机）。

## 1. HEAD / 和 GET /

根路径连通性探针。Claude Code 在建立连接前发送 `HEAD /` 作为健康检查，代理返回 HTTP 200 空响应。

```bash
curl -I http://127.0.0.1:3392/
# HTTP/1.1 200 OK
```

## 2. POST /v1/messages

代理 Anthropic Messages API，支持流式（SSE）与非流式请求。请求经过规范化处理后，路由至配置的 vendor tier 链；若当前 tier 不可用或返回可恢复错误，自动故障转移至下一 tier。用量落账按请求 `User-Agent` 前缀自动归因客户端类别（`client_category`）：`claude-cli/` 记为 `cc`（Claude Code，默认回退值），`pi/` 记为 `pi`（[PI](https://docs.pi.dev/latest/)）；类别由 [客户端接入注册表](../../src/coding/proxy/clients.py) 统一定义，Sessions 页与用量统计按类别分组展示。

### 2.1 请求格式

**请求头**

| 请求头              | 必填 | 说明                                                                              |
| ------------------- | ---- | --------------------------------------------------------------------------------- |
| `Content-Type`      | ✓    | 固定为 `application/json`                                                         |
| `Authorization`     | ✗    | 格式 `Bearer <token>`；对 Anthropic vendor 透传，对其他 vendor 由代理内部凭证管理 |
| `anthropic-version` | ✗    | Anthropic API 版本，建议传 `2023-06-01`；透传至上游                               |
| `anthropic-beta`    | ✗    | Beta 功能标识，透传至上游                                                         |

> `hop-by-hop` 头（如 `Connection`、`Transfer-Encoding`）会在转发前自动过滤。

**请求体参数**

| 字段             | 类型            | 必填 | 约束                                                  | 说明                                                                                                            |
| ---------------- | --------------- | ---- | ----------------------------------------------------- | --------------------------------------------------------------------------------------------------------------- |
| `model`          | string          | ✓    | 非空                                                  | 目标模型标识。经 [`model_mapping`](./vendors.md#5-model_mapping--模型映射规则) 规则映射后路由至实际 vendor 模型 |
| `messages`       | array           | ✓    | 至少 1 条；`user`/`assistant` 交替；末尾必须为 `user` | 对话历史                                                                                                        |
| `max_tokens`     | integer         | ✗    | > 0                                                   | 最大输出 token 数                                                                                               |
| `stream`         | boolean         | ✗    | 默认 `false`                                          | 是否以 SSE 流式返回                                                                                             |
| `temperature`    | number          | ✗    | `[0, 2]`                                              | 采样温度                                                                                                        |
| `top_p`          | number          | ✗    | `(0, 1]`                                              | Top-p 采样                                                                                                      |
| `top_k`          | integer         | ✗    | ≥ 1                                                   | Top-k 采样                                                                                                      |
| `stop_sequences` | array[string]   | ✗    |                                                       | 提前停止的字符串序列                                                                                            |
| `system`         | string \| array | ✗    |                                                       | 系统提示词                                                                                                      |
| `tools`          | array           | ✗    |                                                       | 工具定义                                                                                                        |
| `tool_choice`    | object          | ✗    |                                                       | 工具选择策略                                                                                                    |
| `thinking`       | object          | ✗    | 需 `budget_tokens`；部分 vendor 不支持                | Extended Thinking 配置                                                                                          |
| `metadata`       | object          | ✗    |                                                       | 用户元数据，透传至上游                                                                                          |

**消息 content block 类型**

| 类型          | 适用角色           | 必填字段                               | 说明                                    |
| ------------- | ------------------ | -------------------------------------- | --------------------------------------- |
| `text`        | `user`/`assistant` | `text`                                 | 纯文本                                  |
| `image`       | `user`             | `source`                               | 图片；部分 vendor 不支持                |
| `tool_use`    | `assistant`        | `id`（`toolu_` 前缀）、`name`、`input` | 模型发起工具调用                        |
| `tool_result` | `user`             | `tool_use_id`、`content`               | 工具调用结果                            |
| `thinking`    | `assistant`        | `thinking`、`signature`                | Extended Thinking；跨 vendor 时自动剥离 |

### 2.2 非流式响应

**成功响应（HTTP 200）**

```json
{
  "id": "msg_01XFDUDYJgAACzvnptvVoYEL",
  "type": "message",
  "role": "assistant",
  "content": [
    { "type": "text", "text": "你好！我是 Claude。" }
  ],
  "model": "claude-sonnet-4-6",
  "stop_reason": "end_turn",
  "stop_sequence": null,
  "usage": {
    "input_tokens": 14,
    "output_tokens": 32,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 0
  }
}
```

**`stop_reason` 枚举**

| 值              | 含义                   |
| --------------- | ---------------------- |
| `end_turn`      | 模型自然输出完毕       |
| `tool_use`      | 模型发起工具调用       |
| `stop_sequence` | 触发了停止序列         |
| `max_tokens`    | 达到 `max_tokens` 上限 |

### 2.3 流式响应（SSE）

设置 `"stream": true`，响应以 `text/event-stream` 格式逐块下发。

**SSE 事件类型**

| 事件类型              | 说明                                           |
| --------------------- | ---------------------------------------------- |
| `message_start`       | 消息开始，包含初始元数据                       |
| `content_block_start` | 新的 content block 开始                        |
| `content_block_delta` | 增量数据（`text_delta` 或 `input_json_delta`） |
| `content_block_stop`  | 当前 content block 结束                        |
| `message_delta`       | 消息级增量（`stop_reason` + `usage`）          |
| `message_stop`        | 消息结束                                       |
| `ping`                | 心跳                                           |
| `error`               | 流式错误                                       |

> 流式模式下，一旦 SSE 流开始发送，代理不再进行 tier 级别的故障转移。若中途出现错误，以 `event: error` 事件通知客户端。

### 2.4 错误响应

**错误结构**

```json
{
  "error": {
    "type": "invalid_request_error",
    "message": "详细错误描述",
    "details": ["原因1", "原因2"]
  }
}
```

**HTTP 状态码对照**

| HTTP 状态码 | `error.type`            | 触发场景                      | 可重试 |
| ----------- | ----------------------- | ----------------------------- | ------ |
| `400`       | `invalid_request_error` | 请求格式不合规、无兼容 vendor | ✗      |
| `401`       | `authentication_error`  | 无有效认证凭证                | ✗      |
| `403`       | `permission_error`      | 权限不足                      | ✗      |
| `429`       | `rate_limit_error`      | 所有 vendor 均触发速率限制    | ✓      |
| `500`       | `api_error`             | 代理内部异常                  | ✓      |
| `502`       | `api_error`             | 所有 vendor 均不可达          | ✓      |
| `503`       | `authentication_error`  | Token 获取失败                | ✓      |
| `501`       | `not_implemented`       | 请求的端点无可用 vendor 处理  | ✗      |

某层失败后，若后面的层都因熔断、限流或不兼容没法再试，代理交出最后一次真实的上游错误（上游有响应就原样返回该响应，抛异常按上表处理）；一层都没试过时才回 `400`「无可用供应商层级」。

### 2.5 请求规范化行为

代理在转发前自动进行规范化，对调用方透明。

**自动修复（静默处理）**

| 问题                                       | 处理方式                                                                                            |
| ------------------------------------------ | --------------------------------------------------------------------------------------------------- |
| `tool_use_id` 格式不符（非 `toolu_` 前缀） | 自动重写为合规格式                                                                                  |
| `tool_result` 出现在 `assistant` 消息中    | 收集该 block；转发至 Anthropic tier 时执行重定位，其他 vendor 保留原位不变（首次触发 WARNING 日志） |
| `tool_use` 缺少合法 ID                     | 自动生成新 ID                                                                                       |

**致命验证错误（返回 HTTP 400）**

| 场景                                        | 错误示例                                               |
| ------------------------------------------- | ------------------------------------------------------ |
| `tool_use` block 缺少 `id` 字段             | `"tool_use block is missing 'id' field"`               |
| `tool_use` block 缺少 `name` 字段           | `"tool_use block missing name for id rewrite"`         |
| `tool_result` block 缺少 `tool_use_id` 字段 | `"tool_result block is missing 'tool_use_id' field"`   |
| `tool_result` 引用不存在的 `tool_use_id`    | `"tool_result references unknown tool_use_id"`         |
| 消息角色不交替                              | `"messages must alternate between user and assistant"` |
| `messages` 末尾不是 `user` 消息             | `"last message must be from user"`                     |

**Thinking Block 跨 Vendor 处理**：请求路由至非 Anthropic vendor 时，assistant 历史消息中的 `thinking` block 会被自动剥离（包含仅 Anthropic 可验证的 `signature`）。不影响当前轮次的 `thinking` 功能配置。

## 3. POST /v1/messages/count_tokens

Token 计数 API 透传。支持所有提供 Anthropic 兼容端点的供应商。

```bash
curl -X POST http://127.0.0.1:3392/v1/messages/count_tokens \
  -H "Content-Type: application/json" \
  -H "anthropic-version: 2023-06-01" \
  -d '{"model":"claude-sonnet-4-6","messages":[{"role":"user","content":"Hello"}]}'
```

| 响应码 | 说明                      |
| ------ | ------------------------- |
| `200`  | 成功，返回 token 计数结果 |
| `501`  | 无可用 vendor 处理此端点  |
| `502`  | 上游 API 不可达           |

## 4. GET /health

健康检查。

```bash
curl http://127.0.0.1:3392/health
# {"status":"ok"}
```

## 5. GET /api/status

查询所有层级的熔断器、配额守卫、周级配额守卫、Rate Limit 及诊断信息。

```bash
curl http://127.0.0.1:3392/api/status
```

**返回示例**：

```json
{
  "tiers": [
    {
      "name": "zhipu",
      "circuit_breaker": {
        "state": "closed",
        "failure_count": 0,
        "current_recovery_seconds": 30
      },
      "quota_guard": {
        "state": "within_quota",
        "window_usage_tokens": 452000000,
        "budget_tokens": 1000000000,
        "usage_percent": 45.2
      },
      "rate_limit": {
        "is_rate_limited": false,
        "remaining_seconds": 0
      }
    },
    {
      "name": "anthropic",
      "circuit_breaker": {
        "state": "closed",
        "failure_count": 0
      }
    }
  ],
  "passthrough": [
    {
      "name": "antigravity-gateway",
      "diagnostics": {
        "concurrency": {
          "gemini-4-hydrogen": {
            "mode": "monitor",
            "in_use": 1,
            "pending": 0,
            "peak_pending_recent": 0,
            "limit": null,
            "available": null
          }
        }
      }
    }
  ]
}
```

`passthrough` 列出不在路由链里的透传通道的在途生成请求（目前只有 Antigravity gateway，未启用或还没有生成请求时为空数组），形状与 tier 的 `diagnostics.concurrency` 相同，固定是 monitor 模式：只计数，不能经 `PUT /api/concurrency` 改上限。

## 6. POST /api/reset

重置所有层级的弹性设施。支持可选 JSON body 进行运行时 tier 重排序。

```bash
# 仅重置（向后兼容）
curl -X POST http://127.0.0.1:3392/api/reset

# 重置 + 提升 anthropic 到最高优先级
curl -X POST http://127.0.0.1:3392/api/reset \
  -H "Content-Type: application/json" \
  -d '{"vendors": ["anthropic"]}'

# 重置 + 替换整条链路顺序
curl -X POST http://127.0.0.1:3392/api/reset \
  -H "Content-Type: application/json" \
  -d '{"vendors": ["zhipu", "anthropic", "copilot"]}'
```

**重排序语义**：
- 单个 vendor：提升到最高优先级，其余保持相对顺序
- 多个 vendor：替换整个 N-tier 链路顺序

**重置范围**：circuit_breaker（→ CLOSED）、quota_guard（→ WITHIN_QUOTA）、weekly_quota_guard（→ WITHIN_QUOTA）、rate_limit deadline（→ 清除）。

> **仅复位状态，不清用量**：配额守卫的滑动窗口用量计数（`window_usage_tokens` / `usage_percent`）**原样保留**。该基线仅在进程启动时从数据库回填，一旦清零，Dashboard 的配额百分比会永久停在 0% 直到重启。若某 vendor 窗口用量确已超过 `token_budget × threshold_percent`，守卫**保持** `QUOTA_EXCEEDED`（不伪造用量），但仍会清除上游 cap 错误卡死标志并把被 `Retry-After` 拉长的探测间隔还原为默认值；真正被解开的是熔断、Rate Limit 与 cap 错误卡死标志。

### 6.1 PUT /api/tier-order

替换整条 N-tier 链路顺序（纯重排序：不重置熔断器 / 配额守卫 / 限流，保留当日用量）。顺序同时**写穿**到 config.db 的 `tiers` section，重启后保持（#285）；不做 generation 热切换，运行态不受影响。

```bash
curl -X PUT http://127.0.0.1:3392/api/tier-order \
  -H "Content-Type: application/json" \
  -d '{"vendors": ["zhipu", "anthropic", "copilot"]}'
# {"ok": true, "tier_order": ["zhipu", "anthropic", "copilot"], "persisted": true, "tiers_revision": 3}
```

`vendors` 必须覆盖当前全部启用 vendor；重复 / 未知 / 缺失返回 400（此时存储与运行时都不变）。`persisted=false` 表示运行时已重排但未能写入 config.db（`persist_error` 给出原因：legacy 只读、存储未初始化或暂不可用），重启后回到配置顺序。`POST /api/reset` 带 `vendors` 的重排序同样写穿。远程访问（[server.remote_admin=token](../arch/config-reference.md)）须带 `X-Coding-Proxy-Admin`。

### 6.2 PUT /api/concurrency

运行时修改某 vendor 某模型的 Model Calling 并行度，并写穿到 config.db 的 `vendors.<type>.concurrency.models`（#285）。

```bash
curl -X PUT http://127.0.0.1:3392/api/concurrency \
  -H "Content-Type: application/json" \
  -d '{"tier": "zhipu", "model": "glm-5.4", "limit": 7}'
# {"ok": true, "tier": "zhipu", "model": "glm-5.4", "limit": 7, "persisted": true, "vendors_revision": 5}
```

`limit` 为 1~20 的整数；请求体或字段形状不对返回 400；monitor 模式（未配置 concurrency）的 vendor 返回 422。

### 6.3 Session-Vendor 绑定

- `PUT /api/session-vendor`：为 session key 绑定 vendor 优先级与可选的模型覆盖（Model Bind），`GET` 列出、`DELETE /api/session-vendor/{session_key}` 解除。绑定只被路由链消费，**对走路由链的客户端（Claude Code `cc` / `pi`）生效**；会话只来自透传通道（`antigravity` / `api`）时返回 422（#327，此前返回 200 后静默不生效），无用量记录的新会话照常可绑。

```bash
curl -X PUT http://127.0.0.1:3392/api/session-vendor \
  -H "Content-Type: application/json" \
  -d '{"session_key": "<key>", "model": "glm-5.4"}'
```

## 7. GET /api/copilot/diagnostics

返回 Copilot 认证与交换链路的脱敏诊断信息。

```bash
curl http://127.0.0.1:3392/api/copilot/diagnostics
```

若 Copilot 供应商未启用，返回 404。

## 8. GET /api/copilot/models

按需探测当前 Copilot 会话可见的模型列表。

```bash
curl http://127.0.0.1:3392/api/copilot/models
```

需要有效的 Copilot 凭证；凭证无效时返回 503。

## 9. GET /api/reauth/status

查询运行时重认证状态。登录进行中时带 `prompt`（授权链接或设备码），供远端 Dashboard / CLI 回显「用户接下来要做什么」——浏览器只在代理所在主机弹出（#283）。

```bash
curl http://127.0.0.1:3392/api/reauth/status
# {"providers": {"google": {"state": "pending", "prompt": {"provider": "google", "auth_url": "https://accounts.google.com/o/oauth2/v2/auth?..."}}}}
# github 形态：{"provider": "github", "verification_url": "https://github.com/login/device", "user_code": "ABCD-1234"}
```

`state` 取 `idle` / `pending` / `completed`（附 `completed_ago_seconds`）/ `failed`（附 `error`）。

## 10. POST /api/reauth/{provider}

手动触发指定 provider 的运行时重认证。

```bash
curl -X POST http://127.0.0.1:3392/api/reauth/github
# HTTP/1.1 202 Accepted
# {"status":"reauth requested"}
```

| 参数         | 说明                               |
| ------------ | ---------------------------------- |
| `{provider}` | provider 名称：`github` / `google` |

返回 202 表示重认证请求已接收，用户需在浏览器中完成授权；授权链接 / 设备码经 `GET /api/reauth/status` 的 `prompt` 回传（`coding-proxy auth reauth` 会在终端打印并等待结果）。Google 回调等待全程异步且带 2 分钟超时，不再阻塞代理事件循环。

## 11. 配置管理端点

读写配置存储（`~/.coding-proxy/config.db`）的管理 API，需携带请求头 `X-Coding-Proxy-Admin: <token>`（token 由 `coding-proxy config token` 输出；缺失或不符返回 401）。请求体必须为 `application/json`。

### 11.1 GET /api/config

返回 Config 页所需的完整视图：`mode`（`store` / `legacy_readonly` / `degraded` / `defaults`）、`values`（当前生效值，密钥字段省略）、`defaults`（包内默认值）、`revisions`（per-section 乐观并发版本）、`secrets`（每个密钥路径的 `{kind, env_var?, resolved, hint, default_env?, recorded}`，无明文；`kind` 取 `stored` / `env` / `empty` / `default`，`default_env` 为包内默认环境变量名，`recorded` 表示存在 stored/env 密钥记录——目标地址变化触发的清空只作用于有记录的密钥）、`sources`（env / cli 覆盖来源）、`running`（运行中的 generation 状态）、`registry`（字段元数据）。

```bash
curl -H "X-Coding-Proxy-Admin: $TOKEN" http://127.0.0.1:3392/api/config
```

### 11.2 PUT /api/config

提交配置变更：`{"revisions": {section: int}, "sections": {section: 有效值|null}, "reset": [section], "secret_ops": {path: {op: "set"|"clear"|"default_env"|"keep", "value"?}}}`。

- **200**：`{revisions, applied, apply_error, cleared_secrets, reset_runtime}` —— 持久化后在进程内热切换（generation swap）；`applied=false` 时 `apply_error` 说明原因（如 `restart required`）。
- **409**：`{error: "conflict", sections: [...]}` —— 期望 revision 与存储不一致（并发修改），重读 `revisions` 后重试。
- **422**：`{errors: [{loc, msg}]}` —— 校验失败，只含字段路径与原因，从不回显输入值。
- **423**：当前以旧 YAML 只读运行（导入未通过等价校验），禁止写入。
- 业务 section（vendors、tiers、failover、model_mapping、pricing、native_api、session_policies）可写；bootstrap section（server、logging、database、auth）经 HTTP 只读（仅 CLI `config set` 可改；例外：`auth.google_client_secret` 可经 `secret_ops` 在线修改，CLI 对应 `config set-secret`）。
- vendor 的 `base_url` / `token_url` 变化时，未在同一请求显式 `set` / `clear` 的密钥自动清空（防密钥发往新目标），响应 `cleared_secrets` 列出；新目标即包内默认端点时（`reset` / 改回默认）保留密钥，`cleared_secrets` 为空。

```bash
curl -X PUT -H "X-Coding-Proxy-Admin: $TOKEN" http://127.0.0.1:3392/api/config \
  -H "Content-Type: application/json" \
  -d '{"revisions": {"tiers": 0}, "sections": {"tiers": ["zhipu", "anthropic"]}}'
```

### 11.3 变更历史与回滚

每次成功写入（Dashboard 保存 / CLI / Overview 运行时调整写穿 / 回滚本身）在 config.db 记一条历史，保留最近 50 条。快照只含非密钥 section 的覆盖值；回滚只还原可编辑 section，不改动密钥与 bootstrap 字段。

```bash
# 列表（新 → 旧）：sections / secret_paths 为该次变更，diff 为与当前存储有差异的 section
curl -H "X-Coding-Proxy-Admin: $TOKEN" "http://127.0.0.1:3392/api/config/history?limit=50"

# 单条差异预览：changes[] 给出有差异 section 的 当前值 → 快照值
curl -H "X-Coding-Proxy-Admin: $TOKEN" http://127.0.0.1:3392/api/config/history/12

# 回滚并在线生效（响应同 PUT /api/config，另带 rolled_back）
curl -X POST -H "X-Coding-Proxy-Admin: $TOKEN" http://127.0.0.1:3392/api/config/history/12/rollback            # 回到 #12 之后的配置
curl -X POST -H "X-Coding-Proxy-Admin: $TOKEN" "http://127.0.0.1:3392/api/config/history/12/rollback?mode=before"  # 撤销 #12（之前的配置；没有更旧条目即恢复默认）
```

目标与当前无差异、条目不存在或模式非法时返回 409 / 409；存储不可用返回 503。Dashboard 入口：Config → System → History。

## 12. Dashboard 端点

为 [Dashboard 看板](./dashboard.md)提供数据的 API 端点。

### 12.1 GET /dashboard

返回 Dashboard HTML 页面。

```bash
curl http://127.0.0.1:3392/dashboard
```

### 12.2 GET /api/dashboard/summary

返回 Dashboard 汇总数据（今日 + 所选区间）。

```bash
curl "http://127.0.0.1:3392/api/dashboard/summary?days=7"
```

| 参数   | 类型 | 默认值 | 说明             |
| ------ | ---- | ------ | ---------------- |
| `days` | int  | `7`    | 统计天数（1~90） |

**返回结构**：`version`（版本号）、`today`（今日 KPI）、`range`（区间 KPI）、`failover_stats`（故障转移统计）。

### 12.3 GET /api/dashboard/timeline

返回按天分组的时序数据（用于图表绘制）。

```bash
curl "http://127.0.0.1:3392/api/dashboard/timeline?days=30"
```

| 参数   | 类型 | 默认值 | 说明             |
| ------ | ---- | ------ | ---------------- |
| `days` | int  | `7`    | 统计天数（1~90） |

**返回结构**：`period`（`"day"`）、`count`（天数）、`rows`（按天分组的用量数组）。

### 12.4 GET /api/dashboard/subscriptions

返回三家订阅（Claude Code / GLM / Antigravity）的档位与用量窗口，供 [订阅状态卡片](./dashboard.md#订阅状态)渲染。

```bash
curl http://127.0.0.1:3392/api/dashboard/subscriptions
curl "http://127.0.0.1:3392/api/dashboard/subscriptions?force=glm,antigravity"   # 人工刷新：立即重探
```

**探测时机**：GLM / Antigravity 的上游查询按需执行，供应商闲置不探、有流量时 15 分钟节流；`?force=`（逗号分隔的 `glm` / `antigravity`，其他值忽略）无条件重探指定家，供 Dashboard 的「⟳ 刷新」与「↻ 刷新用量」按钮使用。

**返回结构**：`vendors`（订阅条目数组，固定 3 条：`claude`、`glm`、`antigravity`），每条含 `key`、`plan`（可选，档位名）、`status`（`ok` / `waiting` / `not_configured` / `error`；claude 条目有被动快照时透传上游响应头原值，如 `allowed`）、`error`（仅查询失败时有）、`updated_at`（epoch 秒，claude 快照与主动查询成功的条目有）、`windows`（用量窗口）。每个窗口含 `id`、`label`（完整展示名）、`window`（窗口类别，三家统一为 `5h` / `weekly`，未知类别原样透出）、`group`（模型族短名，仅 Antigravity 有，如 `Gemini`、`Claude+GPT`）、`used_percent`、`reset_epoch`。订阅服务未装配或聚合异常时返回空的 `vendors`，HTTP 状态仍为 200。上游契约与错误隔离见 [订阅状态面板](../arch/subscription-status.md)。

## 13. 原生 API 透传端点

`/api/{openai,gemini,anthropic}/{rest:path}` 三条 catch-all 透传通道（支持 GET/POST/PUT/PATCH/DELETE/HEAD/OPTIONS），供直接调用 OpenAI / Gemini / Anthropic 官方 API 的客户端复用 proxy。请求体、query、认证头（`Authorization` / `x-api-key` / `?key=`）字节级透传至对应上游（默认官方域名，可经 `NATIVE_{PROVIDER}_BASE_URL` 或 YAML 覆写），proxy 不保管凭据；响应状态码与错误体原样返回，SSE 流式逐 chunk 中继，全程旁路抽取 usage 落账（`client_category='api'`）。

```bash
export OPENAI_BASE_URL="http://127.0.0.1:3392/api/openai/v1"   # OpenAI SDK
curl http://127.0.0.1:3392/api/gemini/v1beta/models/gemini-3.8-flash:generateContent \
  -H "x-goog-api-key: $GEMINI_API_KEY" -d '{...}'
```

未启用对应 provider 时端点返回 404；上游不可达返回 `502 {"error":{"type":"api_error"}}`。配置参见 [配置字段参考 — native_api](../arch/config-reference.md#10-native_api--原生-api-透传配置)。

## 14. Antigravity 客户端透传端点

`/api/antigravity/{rest:path}` catch-all 透传通道。Antigravity 客户端经 `CLOUD_CODE_URL=http://127.0.0.1:3392/api/antigravity` 接入后，经此抵达的 Cloud Code `v1internal` 协议流量（模型面 `:generateContent` / `:streamGenerateContent` / `:countTokens` 与控制面端点）字节级透传至 Google Antigravity 服务端；代理旁路解析 v1internal 信封落账用量（`client_category='antigravity'`，vendor 标签 `antigravity-gateway`，会话粒度取自信封内 `Conversation ID`），并把首条用户请求 `<USER_REQUEST>` 壳内的原文写入 `session_meta.title`（首写胜出，空标题由后续请求补写），经 `GET /api/dashboard/sessions` 的 `title` 字段返回；无壳请求不写标题，不影响透传。不转换协议、不保管凭据。覆盖范围（2026-12-22 按 Antigravity 2.41.1 核对）：当前桌面版的模型调用与控制面都经本端点，生产自 2026-11-28 起有 `generate_content` 落账，控制面请求落账 `unknown` / 0 token 属预期；2.32.1 等旧版只接管控制面、模型流直连 `generativelanguage.googleapis.com`，详见 [配置字段参考 — antigravity_gateway](../arch/config-reference.md#12-antigravity_gateway--antigravity-客户端透传配置)。

```bash
export CLOUD_CODE_URL="http://127.0.0.1:3392/api/antigravity"   # Antigravity 侧
```

上游默认 `https://daily-cloudcode-pa.googleapis.com`，可经 `ANTIGRAVITY_GATEWAY_BASE_URL` 覆写；未启用时端点返回 404。配置与接入指引参见 [配置字段参考 — antigravity_gateway](../arch/config-reference.md#12-antigravity_gateway--antigravity-客户端透传配置) 与 [用户指引 § 4.8](../user-guide.md#48-antigravity_gateway--antigravity-ide-客户端透传)。

## 15. Dashboard Clients 接入 API

Coding Agent 客户端接入注册表的读写端点（Dashboard → Config → Clients 页签消费），鉴权与 `/api/config` 同口径（`X-Coding-Proxy-Admin` 请求头）。客户端元数据、UA 识别规则与接入产物由 [客户端接入注册表](../../src/coding/proxy/clients.py) 单点定义，新增客户端时在该模块追加一条 `ClientDescriptor` 即可同时进入识别与展示链路。

### 15.1 GET /api/dashboard/clients

返回全部内置客户端的接入元数据、接入产物（按当前访问地址生成）与 PI `models.json` 文件状态：

```bash
curl http://127.0.0.1:3392/api/dashboard/clients -H "X-Coding-Proxy-Admin: $TOKEN"
```

返回结构：`base_url`（本次请求的代理地址，产物据此生成）与 `clients` 数组，每条含 `category`（`cc` / `pi`）、`label`、`docs_url`、`session_attribution`（会话归因能力说明）、`artifacts`（`env` / `models_json` 等产物条目，含 `language`、`code`、`hint`）、`file_state`（仅 PI：`path`、`exists`、`configured`、`current_base_url`；CC 为 `null`）。

### 15.2 POST /api/dashboard/clients/{category}/setup

执行客户端一键接入动作。当前仅 `pi` 支持：把 `baseUrl`、`apiKey`、`compat` 三键合并写入 `~/.pi/agent/models.json` 的 `providers.anthropic`（目录经 `PI_CODING_AGENT_DIR` 覆盖），其余既有内容原样保留；文件有变化时先备份为 `models.json.bak-<时间戳>`，落盘走临时文件 + 原子替换，目标状态已满足时幂等返回 `changed: false`。

返回结构：`changed`、`path`、`backup`（有备份时）、`state`（写入后的文件状态）。错误形态：未知 `category` 返回 404；`cc` 等无文件动作的客户端返回 400；`models.json` 不是合法 JSON 或根节点非对象时返回 422 且不改动原文件。
