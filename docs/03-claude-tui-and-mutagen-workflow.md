# 03 - Claude Code TUI 交互与 Mutagen 协同工作流

本章说明如何在 Linux 工作站上通过 **`tmux` + 原生 Claude Code TUI + Mutagen 双向同步**实现低风险、零折腾的日常科研协作。

---

## 一、 「Claude Code TUI 跳板」三种形态对比

| 形态 | 机制 | 结论与原因 |
| :--- | :--- | :--- |
| **`SSH + tmux + 工作站原生 Claude Code TUI`** | 连入工作站进入个人 `tmux`，直接在终端使用 `claude`；Mutagen 把修改实时同步回本地 PC | **推荐主力**：只走加密 SSH 通道，零额外 Web/Docker 占内存，受 CERN 2FA 保护，本地浏览器无需直连 `claude.ai` |
| **官方 `claude remote-control` (`claude rc`)** | 工作站出站连 Anthropic 中继，通过手机 App 或 `claude.ai/code` 网页远程控制 | **不建议作主力**：境外成员打开 `claude.ai/code` 反而易触发网页端地区风控，且相当于在 CERN 2FA 之外打开了远端 Shell 执行通道 |
| **把一个 `claude` 进程套壳给多人共用** | 用脚本/Web 轮询转发多人提问到同一订阅账号 | **明确禁止**：违反服务条款且破坏一账号一自然人隔离 |

---

## 二、 纯 Linux 个人订阅认证（开箱即用）

在 Linux 工作站上，每位成员登录各自同名账号后执行：
```bash
claude auth login
```
- 个人凭据直接安全保存在各自家目录 `~/.claude/` 下，配合 `chmod 700 /home/<user>` 彼此完全隔离。
- 不同于 macOS 需要反复解锁 Login Keychain，Linux 下在 SSH + `tmux` 中调用 `claude` **没有任何钥匙串锁死问题**，真正实现开箱即用。
- **提醒**：再次确认每位成员已在自己 Claude 账号的 **Settings -> Privacy** 关闭了“模型训练（Help improve Claude）”。

---

## 三、 Mutagen + 本地 Git 审查协同工作流

```mermaid
flowchart LR
    Local["本地 PC 项目目录\n(日常编码 + Git 仓库与 diff 审查)"] <-->|"Mutagen two-way-safe\n(忽略 .git 与大文件)"| Remote["工作站 ~/synced/project\n(无 .git，专供运行 Claude Code)"]
    Remote --> TUI["tmux 内 Claude Code TUI\n(读写源码 + 跑轻量测试)"]
```

### 为什么推荐忽略 `.git`，在本地 PC 做 Git 操作？
1. **防损坏**：双端并发写 `.git/index` 极易产生冲突锁文件把本地仓库搞乱。
2. **天然保留人类 Review 痕迹**：工作站端没有 `.git` 凭据，Claude 修改完代码自动同步回你电脑后，你在本地跑一下 `git diff`，看清楚每一行改动再亲自 `git commit` / `git push`——既安全又省心。

### 忽略清单要点（见 [configs/client/mutagen.yml.example](../configs/client/mutagen.yml.example)）
- 忽略版本控制与敏感文件：`.git/`、`.env*`、`*.pem`、`*.key`、`*keytab*`
- 忽略大体积物理数据：`*.root`、`*.h5`、`*.hdf5`、`*.parquet`、`*.tar.gz`（防止跨洲同步卡死并塞满小容量 NVMe）
- 忽略语言依赖与构建目录：`node_modules/`、`.venv/`、`__pycache__/`、`build/`、`dist/`

---

## 四、 极简 Claude Code 安全护栏

5–6 人小团队无需把权限规则写得过于繁琐导致干活处处卡顿，只需在每人工作站 `~/.claude/settings.json` 放入 [configs/workstation/claude-settings.example.json](../configs/workstation/claude-settings.example.json) 中的核心保护（拦截读取 `~/.ssh/**`、`**/.env*`、`*keytab*` 以及拦截 `sudo *`、`rm -rf /*`、`ssh -R *`），既防提示词注入误删文件，又不影响正常科研测试。

---

## 五、 按需调用本地 PC 算力（`pc-run` CLI 与原生 MCP 双模式）

为了兼顾**“工作站省资源、不放开反向 SSH 也不增加 Anthropic 代理风控”**以及**“由 Claude 自主决定要不要跑测试/编译”**，本项目通过 `cern-claude` 套件提供了一套零外部依赖的文件队列桥接机制：
1. 工作站端单文件 [remote_cli.py](../src/cern_claude/remote_cli.py)（部署为 `~/.local/bin/pc-run`）同时支持两种调用方式：
   - **原生 stdio MCP 模式（推荐）**：通过 `cern-claude deploy --register-mcp` 自动向 Claude Code 注册 `pc-run --mcp`，Claude 会直接看到带完整 Schema 的 `ping_pc` 与 `run_on_pc` 结构化工具。
   - **CLI 模式**：未开 MCP 时，Claude 也可根据项目 `CLAUDE.md` 直接在终端执行 `pc-run pytest tests/ -v`。
2. 请求通过 Mutagen 原子队列同步至本地 PC 的 [runner.py](../src/cern_claude/runner.py)（由 `cern-claude up` 拉起），校验白名单与工作目录边界后，利用**本地 PC 的 CPU/GPU/Conda 环境**跑完任务并将 stdout/stderr 与退出码原子写回工作站。
3. 本机单元测试与租用普通测试服务器的完整联调步骤，详见 [06 - 本机自测与租用测试服务器全链路指南](06-test-server-and-local-runner-guide.md)。
