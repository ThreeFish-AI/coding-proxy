# coding-proxy CI/CD 发布运维手册

> **版本**：v2 — 反映当前 [`release.yml`](../../.github/workflows/release.yml) 单一流水线的实际实现（三阶段：build → TestPyPI → `pypi` environment 审批后提升为 stable 并发布到 PyPI）。
> v1 描述的 `release.yml` + `promote.yml` 双流水线已随 `promote.yml` 的删除（commit `6bbb563`）废止，本文据此重写；若工作流再有调整，以 YAML 为准并同步本文。

**目录**

- [1. 概述](#1-概述)
- [2. 前置条件](#2-前置条件)
- [3. 标准发布流程](#3-标准发布流程)
- [4. 流水线详解](#4-流水线详解)
- [5. 热修复发布](#5-热修复发布)
- [6. 回滚程序](#6-回滚程序)
- [7. 故障排查](#7-故障排查)
- [8. 工作流文件参考](#8-工作流文件参考)
- [附录 A：术语对照表](#附录-a术语对照表)
- [附录 B：版本号规范](#附录-b版本号规范)
- [附录 C：外部参考文献](#附录-c外部参考文献)

---

## 1. 概述

### 1.1 文档定位与目标读者

本文是维护者发布 coding-proxy 到 PyPI 的操作手册：覆盖一次性配置、标准发布、热修复、回滚与故障排查。读者为拥有仓库写权限与 PyPI 发布权限的维护者。

### 1.2 架构设计理念

| 原则                         | 实现                                                                                                                                                 | 对应理念                         |
| ---------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------- |
| **单一入口，预发布起步**     | 只有 GitHub Release `published` 事件触发流水线；所有发布都从 prerelease 起步，经 TestPyPI 验证后提升                                   | 渐进式发布                       |
| **人工审批与发布合并**       | `pypi` environment 的 Required reviewers 是生产发布唯一的人工门；审批通过后同一 job 顺序执行「提升 Release → 发布到 PyPI」              | 最小权限 + 单次审批              |
| **零密钥生产发布**           | PyPI 走 OIDC Trusted Publishing（`id-token: write` + `environment: pypi`），TestPyPI 走 API Token                                                      | 短期令牌，无持久化密钥           |
| **矩阵构建、产物复用**       | 3.12 / 3.13 / 3.14 三路构建后上传 artifacts；TestPyPI 与 PyPI 两个发布 job 下载同一批产物（`skip-existing`）                               | 可复现构建                       |
| **不可中断的发布流水线**     | `concurrency.cancel-in-progress: false`                                                                                                               | 发布过程不被后续提交打断         |

### 1.3 流水线总览

```mermaid
flowchart LR
    subgraph RW["release.yml<br/>（触发：GitHub Release published）"]
        B["Stage 1 build<br/>矩阵 py3.12 / 3.13 / 3.14<br/>python -m build → twine check → upload artifact"]
        T["Stage 2 publish-testpypi<br/>needs build · if release.prerelease == true<br/>environment: testpypi（无审批）<br/>→ TestPyPI"]
        P["Stage 3 publish-to-pypi<br/>needs publish-testpypi<br/>environment: pypi（⏸ 人工审批）<br/>① 提升 Release 为 stable / Latest<br/>② → PyPI（OIDC）"]
        B --> T --> P
    end
    Dev["维护者<br/>创建 prerelease Release"] --> RW
    style Dev fill:#3498db,color:#fff
    style B fill:#2874a6,color:#fff
    style T fill:#f39c12,color:#000
    style P fill:#27ae60,color:#fff
```

**图 1-1：`release.yml` 三阶段串行流水线**

> ⚠️ Release 必须以 **prerelease** 创建。两个发布 job 都带 `if: github.event.release.prerelease == true`，以 stable 直接创建的 Release 不会发布任何产物（见 [5. 热修复发布](#5-热修复发布)）。

---

## 2. 前置条件

### 2.1 权限要求

| 操作                        | 所需权限                               | 说明                                        |
| --------------------------- | -------------------------------------- | ------------------------------------------- |
| 创建 GitHub Release         | `contents: write`                      | 推送 tag 并创建 Release 记录（触发流水线）  |
| 审批 `pypi` environment     | 被指定为 Required reviewer             | 生产发布的唯一人工审批门                    |
| 配置 GitHub Environments    | Admin / Owner                          | Settings > Environments                     |
| 配置 Trusted Publishers     | PyPI Owner 或 Maintainer               | PyPI 后台 Manage account > Publishing       |
| 管理 TestPyPI API Token     | TestPyPI 账号 + 仓库 Secrets 写权限    | `TEST_PYPI_API_TOKEN`                       |

### 2.2 认证方案

两个发布目标各用一种认证：

| 目标      | 认证方式                 | 配置                                                                                                       |
| --------- | ------------------------ | ---------------------------------------------------------------------------------------------------------- |
| TestPyPI  | API Token（仓库 secret） | Secret `TEST_PYPI_API_TOKEN`，取自 [TestPyPI API tokens](https://test.pypi.org/manage/account/token/)       |
| PyPI      | OIDC Trusted Publishing  | [PyPI Publishing](https://pypi.org/manage/account/publishing/) 添加 publisher：仓库 `ThreeFish-AI/coding-proxy`，Workflow `release.yml`，Environment `pypi` |

> ⚠️ 流水线没有 API Token 发布到 PyPI 的回退路径：`publish-to-pypi` 只声明 `id-token: write`，不读 `PYPI_API_TOKEN`。Trusted Publisher 未配置时该 job 会认证失败。

### 2.3 工具链版本锁定

| 工具           | 版本 / 引用                         | 来源 (Action)                            | 与项目配置的对齐关系                                                       |
| -------------- | ----------------------------------- | ---------------------------------------- | -------------------------------------------------------------------------- |
| Python         | `["3.12", "3.13", "3.14"]` (matrix) | `actions/setup-python@v5`                | 对齐 [`pyproject.toml`](../../pyproject.toml) 中 `requires-python = ">=3.12"` |
| uv             | v4                                  | `astral-sh/setup-uv@v4`                  | 项目强制包管理器                                                            |
| build / twine  | latest                              | `uv pip install --system build twine`    | PEP 517 构建前端（后端 hatchling）与包元数据校验                            |
| Publish Action | `release/v1`                        | `pypa/gh-action-pypi-publish@release/v1` | PyPA 官方发布 Action<sup>[[1]](#ref1)</sup>                                |
| Checkout       | v4                                  | `actions/checkout@v4`                    | `persist-credentials: false` 最小化凭据暴露                                 |
| GitHub Script  | v7                                  | `actions/github-script@v7`               | 提升 Release 元数据（`prerelease=false`, `make_latest=true`）               |

### 2.4 GitHub Environments 配置

| Environment | 关联 Job                   | 保护规则                                                                                |
| ----------- | -------------------------- | --------------------------------------------------------------------------------------- |
| `testpypi`  | `publish-testpypi`         | 无审批（预发布验证通道）；URL `https://test.pypi.org/p/coding-proxy`                    |
| `pypi`      | `publish-to-pypi`          | Required reviewers ≥ 1 人 + wait timer（当前配置：1 名 reviewer、120 分钟）；URL `https://pypi.org/p/coding-proxy` |

`pypi` 的 wait timer 与 reviewer 共同构成生产发布的最后防线：即便 Release 被误建为可发布，也需等 timer 到点后由 reviewer 明确批准。

---

## 3. 标准发布流程

### 3.1 流程总览

```mermaid
sequenceDiagram
    participant Dev as 维护者
    participant GH as GitHub
    participant RW as release.yml
    participant TP as TestPyPI
    participant PY as PyPI

    Dev->>GH: ① 推送 tag v0.x.y
    Dev->>GH: ② 创建 Release（--prerelease）
    GH->>RW: release.published 事件
    RW->>RW: ③ build：三路构建 + twine check + 上传 artifacts
    RW->>TP: ④ publish-testpypi（无审批）
    Dev->>TP: ⑤ 从 TestPyPI 安装并冒烟验证
    Dev->>GH: ⑥ 审批 pypi environment（Actions 页面 / Notifications）
    RW->>GH: ⑦ 提升 Release：prerelease=false, make_latest=true
    RW->>PY: ⑧ OIDC Trusted Publishing 发布
```

**图 3-1：标准发布时序**

### 3.2 详细步骤

#### Step 1：版本号与变更日志

编辑 [`pyproject.toml`](../../pyproject.toml) 的 `version`，并在 [`CHANGELOG.md`](../../CHANGELOG.md) 顶部新增版本条目（格式见 [附录 B](#附录-b版本号规范)）。仓库惯例是把版本号、CHANGELOG 与「本版主轴」说明作为一次 `build(version)` 提交合入基线分支。

#### Step 2：打 tag 并创建 Prerelease Release

```bash
# ─── Step 2a：创建并推送 git tag（tag 本身只触发 CI 质量门，不触发发布）───
git tag -a v0.6.18 -m "v0.6.18"
git push origin v0.6.18

# ─── Step 2b：创建 Prerelease Release（触发 release.yml）───
gh release create v0.6.18 \
  --title "v0.6.18" \
  --notes-file /tmp/release-notes.md \
  --prerelease            # ← 必须带：两个发布 job 都以 prerelease == true 为前提
```

Release 一经 `published`，流水线自动运行：`build` → `publish-testpypi` → `publish-to-pypi`（挂起在审批门）。

#### Step 3：TestPyPI 验证

```bash
# ─── Step 3a：从 TestPyPI 安装 prerelease（隔离环境）───
uv tool install --index-url https://test.pypi.org/simple/ coding-proxy==0.6.18

# ─── Step 3b：冒烟测试 ───
coding-proxy --help
coding-proxy config path
```

| 检查项           | 验证方式                                    | 预期                      |
| ---------------- | ------------------------------------------- | ------------------------- |
| 包可安装         | 上述 `uv tool install`                      | 成功，无缺依赖            |
| 包元数据合法     | `build` job 的 `twine check dist/*`         | `PASSED`                  |
| 版本号正确       | `coding-proxy config path` 输出 / `pip show` | 与 tag 一致               |

> 💡 **提示**：若 TestPyPI 验证发现问题，**不要审批** `pypi` environment——在 Actions 页面取消该 run，修复后打新 tag（递增 patch 号）重新走 Step 2。已发布到 TestPyPI 的版本号不会进入 PyPI。

#### Step 4：审批生产发布

`publish-to-pypi` job 进入 `pypi` environment 后等待 wait timer 到点，再向 Required reviewers 发出审批请求：

```bash
# ─── Step 4a：查看挂起中的运行 ───
gh run list --workflow release.yml --limit 3

# ─── Step 4b：审批（需 reviewer 在 GitHub 网页操作：Actions → 该 run → Review deployments）───
# 审批通过后 job 自动执行：Promote Release → Publish to PyPI

# ─── Step 4c：验证 PyPI 发布结果 ───
gh release view v0.6.18 --json isPrerelease --jq .isPrerelease   # false（已提升为 stable）
uv tool install coding-proxy==0.6.18 --index-url https://pypi.org/simple/
```

| 检查项                  | 预期                                                   |
| ----------------------- | ------------------------------------------------------ |
| GitHub Release          | `prerelease: false`，`make_latest: true`（Latest 徽标） |
| PyPI                    | 新版本出现在 [pypi.org/project/coding-proxy](https://pypi.org/project/coding-proxy/) |
| `publish-to-pypi` 日志  | `✅ Release #<id> (v0.6.18) promoted: prerelease=false, make_latest=true` |

---

## 4. 流水线详解

### 4.1 三个 Job 的职责

| Job                  | needs               | 条件                                    | 关键步骤                                                                                     | 权限                                             |
| -------------------- | ------------------- | --------------------------------------- | -------------------------------------------------------------------------------------------- | ------------------------------------------------ |
| `build`              | —                   | 总是                                    | checkout → setup-python → uv → `python -m build` → `twine check` → `upload-artifact`          | `contents: read`                                 |
| `publish-testpypi`   | `build`             | `release.prerelease == true`            | `download-artifact`（合并三路产物）→ `gh-action-pypi-publish`（TestPyPI，`skip-existing`）   | `contents: read`                                 |
| `publish-to-pypi`    | `publish-testpypi`  | `release.prerelease == true`            | `github-script` 提升 Release → `download-artifact` → `gh-action-pypi-publish`（OIDC）         | `contents: write` + `id-token: write`            |

### 4.2 为什么审批与发布合并在同一个 Job

`pypa/gh-action-pypi-publish` 优先走 OIDC Trusted Publishing，而 OIDC 要求 job 同时声明 `id-token: write` 与 `environment: pypi`。若拆成「审批 job」与「发布 job」，两者都要声明 `environment: pypi`，会造成二次审批；只让发布 job 声明则审批无处挂起。因此 Approval Gate 与发布操作合并在 `publish-to-pypi` 一个 job 内：GitHub 在 job 开始前挂起等待审批，批准后顺序执行提升与发布。

### 4.3 并发控制

| 工作流        | concurrency group                  | cancel-in-progress | 说明                                       |
| ------------- | ---------------------------------- | ------------------ | ------------------------------------------ |
| `release.yml` | `${{ github.workflow }}-${{ github.ref }}` | `false`       | 同一 tag 的发布运行不互相取消；发布不可中断 |
| `ci.yml`      | `${{ github.workflow }}-${{ github.ref }}` | `true`        | 质量门可被后续提交打断                      |

### 4.4 权限最小化

根级别 `permissions: contents: read`；只有 `publish-to-pypi` 提升 `contents: write`（改 Release 元数据）与 `id-token: write`（OIDC）。`build` 的 checkout 使用 `persist-credentials: false`，构建产物阶段不持有仓库写凭据。

---

## 5. 热修复发布

热修复与标准流程**没有区别**：同样打 patch 号 tag、以 `--prerelease` 创建 Release、经 TestPyPI 验证与 `pypi` 审批发布。

> 🔴 **不要**为了「直达 PyPI」而以 stable（不带 `--prerelease`）创建 Release：`publish-testpypi` 与 `publish-to-pypi` 两个 job 都会因 `if: github.event.release.prerelease == true` 不满足而被跳过，得到一个不发布任何产物的 Release；流水线没有 `workflow_dispatch`，只能删除该 Release 后重建。

需要缩短热修复的等待时间，调低 `pypi` environment 的 wait timer（Settings → Environments → `pypi`），而不是绕过预发布通道。

---

## 6. 回滚程序

### 6.1 PyPI 发布不可逆约束

> 🔴 **核心约束**：PyPI **不支持删除或覆写**已发布的版本。一旦某个版本号出现在 PyPI 上，它将永久存在。

回滚不能以「撤回发布」的方式实现，只能采用以下替代策略。

### 6.2 回滚策略选项

| 策略                       | 操作                                     | 适用场景                     | 局限性                                            |
| -------------------------- | ---------------------------------------- | ---------------------------- | ------------------------------------------------- |
| **A. Yank 版本**           | 在 PyPI 标记该版本为 yanked              | 发现严重问题需阻止新用户安装 | 已安装的用户不受影响；不能 un-yank 后替换为新内容 |
| **B. 发布新版本修复**      | 正常发布修复版本（如 v0.6.18 → v0.6.19） | 有代码修复方案可用           | 用户需主动升级                                    |
| **C. 删除 GitHub Release** | 在 GitHub 上删除 Release 记录            | Release notes 有误需修正     | **不影响** PyPI 上的包（两者独立存储）            |

### 6.3 Yank 操作步骤

```bash
uv tool install twine
twine yank coding-proxy 0.6.18
# 如需取消 yank（谨慎操作，仅在确认安全时执行）
twine unyank coding-proxy 0.6.18
```

也可在 [PyPI 项目页](https://pypi.org/project/coding-proxy/) 进入目标版本页点击 **Yank version** 并填写原因。

| 操作                                | Yank 前          | Yank 后              |
| ----------------------------------- | ---------------- | -------------------- |
| `uv tool install coding-proxy`      | 可能安装到此版本 | **不会**安装到此版本 |
| `uv tool install coding-proxy==0.6.18` | 正常安装      | 仍可正常安装         |
| 已安装用户的运行环境                | 正常使用         | **不受影响**         |

### 6.4 修复版完整回滚流程

```mermaid
flowchart TD
    Problem["🔴 发现 v0.6.18 严重问题"] --> Decision{"有代码修复方案?"}
    Decision -- "是 ✅" --> YankOld["① Yank v0.6.18<br/>（阻止新用户安装）"]
    YankOld --> FixCode["② 开发并测试 v0.6.19 修复"]
    FixCode --> ReleaseFix["③ 按标准流程发布 v0.6.19<br/>（prerelease → TestPyPI → 审批 → PyPI）"]
    ReleaseFix --> Announce["④ 公告用户升级"]
    Decision -- "否（等待修复中）" --> YankOnly["① 仅 Yank v0.6.18<br/>（临时阻断新安装）"]
    YankOnly --> Notify["② 通知用户暂缓升级或降级到 v0.6.17"]
    style Problem fill:#e74c3c,color:#fff
    style ReleaseFix fill:#27ae60,color:#fff
    style YankOld fill:#f39c12,color:#000
    style YankOnly fill:#f39c12,color:#000
    style Announce fill:#27ae60,color:#fff
    style Notify fill:#3498db,color:#fff
```

**图 6-1：回滚决策流程**

---

## 7. 故障排查

### 7.1 常见问题速查表

| 现象                                           | 根因                                                        | 排查入口                         | 处理                                                            |
| ---------------------------------------------- | ----------------------------------------------------------- | -------------------------------- | --------------------------------------------------------------- |
| Release 已 published 但两个发布 job 都 skipped  | Release 不是 prerelease（`if` 条件不满足）                  | Actions → 该 run 的 job 列表     | 删除该 Release，带 `--prerelease` 重建                           |
| `publish-to-pypi` 长时间挂在审批门             | `pypi` environment 的 wait timer（120 分钟）尚未到点        | Actions → 该 run → Review deployments | 等 timer 到点后由 reviewer 审批；紧急时调低 timer 后重建 Release |
| `publish-testpypi` 认证失败（403）             | `TEST_PYPI_API_TOKEN` 缺失 / 过期                           | job 日志的 Upload 步骤           | 重新生成 TestPyPI token 并更新 secret；`gh run rerun --failed`  |
| `publish-to-pypi` 认证失败                     | Trusted Publisher 未配置或 Workflow / Environment 名不匹配   | job 日志；PyPI Publishing 页     | 按 [2.2](#22-认证方案) 核对后 rerun                              |
| `twine check` 失败                             | 包元数据（版本号 / 描述 / README）不合法                     | `build` job 日志                 | 修正 `pyproject.toml` 后打新 tag                                |
| CI（`ci.yml`）在 tag 推送上失败                | lint / format / test 任一质量门未过                         | Actions → CI                     | 修复后打新 tag；发布流水线不依赖 CI 结果，务必先等 CI 通过再建 Release |
| 提升 Release 失败（403）                       | `publish-to-pypi` 的 `contents: write` 被仓库策略收回        | job 日志 `Promote GitHub Release` | 恢复 job 权限声明；PyPI 产物已发布时只需手动改 Release 标记     |

### 7.2 认证问题诊断树

```mermaid
flowchart TD
    AuthFail["🔴 发布认证失败"] --> Which{"哪个 job?"}
    Which -- "publish-testpypi" --> CheckSecret{"Secret TEST_PYPI_API_TOKEN<br/>是否存在且有效?"}
    CheckSecret -- "❌" --> Regenerate["TestPyPI → Account settings → API tokens<br/>重新生成并更新仓库 secret"]
    CheckSecret -- "✅" --> CheckRef["核对 YAML 中 secrets.TEST_PYPI_API_TOKEN<br/>拼写与作用域（upload）"]
    Which -- "publish-to-pypi" --> CheckTP{"PyPI Trusted Publisher<br/>是否已配置?"}
    CheckTP -- "❌" --> ConfigTP["PyPI → Manage account → Publishing<br/>添加 release.yml / pypi"]
    CheckTP -- "✅" --> CheckMatch{"Workflow 名 / Environment 名<br/>与 YAML 一致?"}
    CheckMatch -- "❌" --> FixMatch["对照 release.yml 的 name: 与 environment:<br/>修正 PyPI 后台配置"]
    CheckMatch -- "✅" --> CheckPerm{"job permissions 含<br/>id-token: write?"}
    CheckPerm -- "❌" --> FixPerm["publish-to-pypi 需声明<br/>id-token: write"]
    style AuthFail fill:#e74c3c,color:#fff
    style Regenerate fill:#f39c12,color:#000
    style ConfigTP fill:#f39c12,color:#000
    style FixMatch fill:#f39c12,color:#000
    style FixPerm fill:#f39c12,color:#000
    style CheckRef fill:#2874a6,color:#fff
```

**图 7-1：认证问题诊断决策树**

### 7.3 产物下载与本地复现

```bash
# ─── 从 GitHub Actions 下载 build artifact ───
# 1. 仓库 Actions 页 → 对应 Release / Publish Pipeline run
# 2. 进入任一 build Job → 右侧 Artifacts → 下载 dist-py3.12
gh run download <run-id> -n dist-py3.12 -D ./dist

# ─── 本地验证包元数据 ───
uv tool install twine
twine check dist/*

# ─── 隔离安装验证 ───
uv tool install ./dist/coding_proxy-0.6.18-py3-none-any.whl
```

### 7.4 构建环境一致性

- 产物为纯 Python wheel（`py3-none-any`）与 sdist；三路矩阵构建的意义在于验证 `requires-python >= 3.12` 全区间可构建，发布 job 以 `merge-multiple: true` 合并产物并 `skip-existing`，最终上传一份。
- 本地复现构建：`uv sync --dev && uv run python -m build`（与 `build` job 同一命令）。

---

## 8. 工作流文件参考

### 8.1 release.yml 结构索引

[`release.yml`](../../.github/workflows/release.yml)（以文件实际行号为准）：

| 区段                     | 内容                                                                                      |
| ------------------------ | ----------------------------------------------------------------------------------------- |
| `on.release.types`       | `[published]`——唯一触发源；无 `workflow_dispatch`                                          |
| `concurrency`            | `${{ github.workflow }}-${{ github.ref }}`，`cancel-in-progress: false`                   |
| `jobs.build`             | matrix 3.12 / 3.13 / 3.14；`python -m build` → `twine check` → `upload-artifact`          |
| `jobs.publish-testpypi`  | `needs: build`，`if: release.prerelease == true`，`environment: testpypi`，API Token 发布 |
| `jobs.publish-to-pypi`   | `needs: publish-testpypi`，`if: release.prerelease == true`，`environment: pypi`；`github-script` 提升 Release → 下载产物 → OIDC 发布；`timeout-minutes: 1440`（含审批等待） |

### 8.2 关键配置参数速查

| 参数                                   | 值                          | 说明                                             |
| -------------------------------------- | --------------------------- | ------------------------------------------------ |
| 触发事件                               | `release.published`         | 只有 Release 发布才触发                         |
| 发布前提                               | `release.prerelease == true`| 两个发布 job 的共同 `if`                        |
| `pypi` environment wait timer          | 120 分钟                     | Settings → Environments 可调                    |
| `publish-to-pypi` timeout              | 1440 分钟                    | 覆盖审批等待 + 发布执行                         |
| artifact 保留                           | 14 天                        | `upload-artifact.retention-days`                |
| TestPyPI `skip-existing` / `attestations` | `true` / `false`         | TestPyPI 不支持 attestations，必须显式禁用      |

---

## 附录 A：术语对照表

| 中文           | English                 | 释义                                                                            |
| -------------- | ----------------------- | ------------------------------------------------------------------------------- |
| **预发布**     | Prerelease              | 标记为 `prerelease: true` 的 GitHub Release；本仓库所有发布都从这里开始         |
| **提升**       | Promotion               | `publish-to-pypi` 审批后把 Release 改为 `prerelease: false`、`make_latest: true` 并发布到 PyPI |
| **审批门**     | Approval Gate           | `pypi` environment 的 Required reviewers + wait timer                           |
| **受信发布**   | Trusted Publishing (OIDC)| PyPI 基于 GitHub OIDC 令牌的零密钥发布认证                                     |
| **撤回**       | Yank                    | PyPI 对版本打标，阻止不带版本号的安装；不可逆地删除文件                         |

## 附录 B：版本号规范

### B.1 Semantic Versioning

版本号遵循 [`semver.org`](https://semver.org/lang/zh-CN/) `MAJOR.MINOR.PATCH`，写入 [`pyproject.toml`](../../pyproject.toml) 的 `version`，tag 以 `v` 前缀（`v0.6.18`）。「预发布」语义由 GitHub Release 的 `prerelease` 标记承载，**不**体现在版本号后缀里（PyPI 上只有正式版本号）。

### B.2 版本号更新 Checklist

```bash
# ① 编辑 pyproject.toml 的 version（如 0.6.17 → 0.6.18）
# ② CHANGELOG.md 顶部新增「## v0.6.18 - 日期」条目（链接指向 Releases 页）与本版主轴
# ③ 以 build(version) 提交合入基线分支（该提交不触发发布流程）
# ④ git tag -a v0.6.18 && git push origin v0.6.18（触发 CI 质量门）
# ⑤ gh release create v0.6.18 --prerelease …（触发 release.yml，见 3.2）
```

## 附录 C：外部参考文献

<a id="ref1"></a>

- **[1]** PyPA, "Using GitHub Actions to publish Python distributions" — [packaging.python.org](https://packaging.python.org/guides/publishing-package-distribution-releases-using-github-actions-ci-cd-workflows/)
- **[2]** PyPA, "GitHub Action for publishing to PyPI" — [github.com/pypa/gh-action-pypi-publish](https://github.com/pypa/gh-action-pypi-publish)
- **[3]** GitHub Docs, "Using environments for deployment" — [docs.github.com](https://docs.github.com/en/actions/deployment/targeting-different-environments/using-environments-for-deployment)
- **[4]** PyPI, "Yanking and unyanking a release" — [pypi.org](https://pypi.org/help/#yanking)
