# cern-claude —— 一体化托管 Mutagen + 原生远端 Claude Code TUI 协同套件

一套面向 **5–6 人科研课题组** 的极简、零第三方依赖工具与架构方案：**内置自动托管 Mutagen + 一键无缝启动远端官方原版 Claude Code (`cc`) TUI 展示到本地 + 让 Claude 自主决定何时把重活（编译/测试/GPU）交给本地 PC 跑**。

```text
pip install git+https://github.com/colverz/cern-cc-remote.git
cern-claude install-mutagen  ->  cern-claude init  ->  cern-claude deploy --register-mcp  ->  cern-claude open
```

---

## 一、 总体架构（内置 Mutagen + 100% 原生远端 `cc` TUI + 本地算力回流）

```mermaid
flowchart LR
    PC["远程成员本地 PC\n(cern-claude 一体化 CLI\n+ 内置托管 ~/.cern-claude/bin/mutagen\n+ 本地 Git diff 审查)"] -->|"cern-claude open 一键拉起:\nSSH ControlMaster + Mutagen 同步\n+ 后台 local-runner + PTY 接管"| Tunnel["测试期: 直连 test-ws\n正式期: lxtunnel.cern.ch (2FA)"]
    Tunnel -->|"同一加密隧道复用"| WS["Linux 服务器 / CERN 工作站\n(持久化 tmux 自动拉起官方原生 claude TUI)"]

    subgraph Bridge["远端单文件 pc-run (~/.local/bin/pc-run)"]
        CLI["CLI 模式: pc-run pytest ..."]
        MCP["原生 MCP 模式: pc-run --mcp\n暴露 ping_pc / run_on_pc 工具"]
    end

    WS --> Bridge
    Bridge <-->|"Mutagen .claude-run/ 原子队列\n(零冲突，无反向 SSH)"| Runner["本地 PC 白名单守护进程\n(shell=False / 路径隔离 / --confirm)"]
    WS -->|"日内瓦 CERN 网络直连官方端点\n(零 OAuth 代理，100% 原版 cc)"| Claude["Anthropic Claude 官方服务\n(一人一账号 + 已关模型训练)"]
```

---

## 二、 为什么选择「原生远端 TUI + 托管 Mutagen」？

| 维度 | 传统手工拼命令 / 第三方 OAuth 网关 | `cern-claude` v0.3.1 整合方案 |
| :--- | :--- | :--- |
| **Mutagen 部署** | 需要每人手工去 GitHub 下压缩包、配 `PATH`、放 `mutagen-agents.tar.gz` | 一条 **`cern-claude install-mutagen`**（支持 `--proxy` / `--mirror`）自动托管到 `~/.cern-claude/bin` |
| **`cc` 体验与风控** | 第三方 OAuth 代理重放极易触发个人订阅封号；手工进 SSH 再敲 `tmux` + `claude` 繁琐 | **`cern-claude open`** 一条命令直达远端原生官方 `cc` TUI（保留 `/plan`、`/compact`、权限确认与全部新特性，零封号代理风控） |
| **调用本地 PC 算力** | 要么工作站跑重活卡死驻场桌面，要么手工复制粘贴报错 | 原生 **MCP (`run_on_pc` / `ping_pc`) + CLI (`pc-run`)**，由远端 `cc` 自主判断何时调用本地 PC CPU/GPU |
| **迁回 CERN 工作站** | 多处手改主机名、代理、同步路径 | 一条 **`cern-claude switch cern-ws`** 无缝切换 |

---

## 三、 文档与工程目录导航

- **快速上手与核心源码**：
  - [QUICKSTART.md](QUICKSTART.md) —— 4 步极速上手与驻场 15 分钟装机指南
  - [pyproject.toml](pyproject.toml) —— 标准 Python 打包配置（零外部依赖，支持 `pip install -e .`）
  - [src/cern_claude/cli.py](src/cern_claude/cli.py) —— 统一 CLI（`install-mutagen`/`init`/`deploy`/`login`/`open`/`up`/`attach`/`status`/`down`/`switch`/`doctor`/`runner`）
  - [src/cern_claude/mutagen_mgr.py](src/cern_claude/mutagen_mgr.py) —— 内置托管 Mutagen 下载、安全解压与同步管理
  - [src/cern_claude/cc_client.py](src/cern_claude/cc_client.py) —— 远端持久化 `tmux` 自动拉起原版 `claude` TUI 与 `claude auth login`
  - [src/cern_claude/remote_cli.py](src/cern_claude/remote_cli.py) —— 独立单文件 `pc-run`（CLI + 原生 stdio MCP Server）
  - [src/cern_claude/runner.py](src/cern_claude/runner.py) —— 本地 PC 白名单守护进程
  - [tests/test_e2e.py](tests/test_e2e.py) —— 标准库自动化端到端测试（含 MCP 协议、Mutagen 安全解压与 TUI 命令构建）
  - [scripts/setup-workstation.sh](scripts/setup-workstation.sh) —— Linux 工作站系统级轻量初始化脚本
- **专题调研文档（`docs/`）**：
  1. [01 - 合规边界与小团队 4 条红线](docs/01-compliance-and-risk-assessment.md)
  2. [02 - 远程接入通道与 Mutagen 传输架构](docs/02-remote-channel-architecture.md)
  3. [03 - Claude Code TUI 交互与 Mutagen 协同工作流](docs/03-claude-tui-and-mutagen-workflow.md)
  4. [04 - 最低配置 Linux 桌面驻场共存与隔离](docs/04-workstation-coexistence-and-isolation.md)
  5. [05 - 最低配置硬件规划与极简部署运维指南](docs/05-hardware-and-deployment-guide.md)
  6. [06 - 本机自测与租用测试服务器全链路指南](docs/06-test-server-and-local-runner-guide.md)
- **参考配置模板（`configs/`）**：
  - 客户端 SSH（CERN 正式版）：[configs/client/ssh_config.example](configs/client/ssh_config.example)
  - 客户端 SSH（租用测试服务器）：[configs/client/ssh_config.test-server.example](configs/client/ssh_config.test-server.example)
  - 客户端 Mutagen：[configs/client/mutagen.yml.example](configs/client/mutagen.yml.example)
  - 项目 AI 指令：[configs/client/CLAUDE.md.example](configs/client/CLAUDE.md.example)
  - 服务端 SSH 加固：[configs/workstation/sshd_config_hardening.conf](configs/workstation/sshd_config_hardening.conf)
  - cgroups v2 隔离：[configs/workstation/systemd-cgroups-isolation.conf](configs/workstation/systemd-cgroups-isolation.conf)
  - `inotify` 内核扩容：[configs/workstation/99-cern-workstation-inotify.conf](configs/workstation/99-cern-workstation-inotify.conf)
  - Claude Code 护栏：[configs/workstation/claude-settings.example.json](configs/workstation/claude-settings.example.json)
