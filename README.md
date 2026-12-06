# cern-claude —— 一体化托管 Mutagen + SSH Socket Bridge + 原生远端 Claude Code TUI

一套面向 **5–6 人科研课题组** 的极简、零第三方依赖协同套件：**内置自动托管 Mutagen + 一键直连远端官方原版 Claude Code (`cc`) TUI + 基于出站 SSH 私有 Unix Socket Bridge 的低延迟本地算力卸载**。

```text
pip install git+https://github.com/colverz/cern-cc-remote.git
cern-claude setup --host test-ws --login  ->  cern-claude open  ->  cern-claude status  ->  cern-claude down
```

---

## 一、 总体架构（v0.4 混合双通道：SSH Socket Bridge + Mutagen 同步）

```mermaid
flowchart LR
    PC["远程成员本地 PC\n(cern-claude 一体化 CLI\n+ 内置托管 Mutagen + Git diff 审查)"] -->|"cern-claude open 一键拉起:\n1. SSH TUI 通道\n2. Mutagen 源码双向同步\n3. 出站 SSH Bridge 长连接"| Tunnel["测试期: 直连 test-ws\n正式期: lxtunnel.cern.ch (2FA)"]
    Tunnel -->|"同一加密渠道"| WS["Linux 服务器 / CERN 工作站\n(持久化 tmux 原生运行 official claude TUI)"]

    subgraph Bridge["远端单文件 pc-run (~/.local/bin/pc-run)"]
        CLI["CLI: pc-run pytest ..."]
        MCP["MCP: pc-run --mcp (ping_pc / run_on_pc)"]
        SOCK["Bridge: pc-run --bridge (0600 Unix Socket)"]
    end

    WS --> Bridge
    SOCK <-->|"首选 (<200ms) 出站 SSH Stdio 通道\nexec 前自动 flush Mutagen"| Runner["本地 PC 白名单守护进程\n(shell=False / 路径隔离 / --confirm)"]
    Bridge -.->|"断线自动无感回退:\n.claude-run/ 文件队列"| Runner
    WS -->|"工作站网络直连官方端点\n(零 OAuth 代理，100% 原版 cc)"| Claude["Anthropic Claude 官方服务\n(一人一账号 + 已关模型训练)"]
```

---

## 二、 v0.4 核心特性

| 维度 | v0.4 架构能力 |
| :--- | :--- |
| **5 条核心命令极简工作流** | `setup`（一站安装 Mutagen + 初始化 + 部署）-> `open`（秒开 TUI + 后台 Bridge/Runner）-> `status`（状态与 `--deep` 全链路体检）-> `switch`（一键迁回 `cern-ws`）-> `down`（收尾清理）；完整保留分步兼容子命令。 |
| **SSH Unix Socket Bridge 加速** | `runner` 主动通过出站长连接在远端 `~/.cache/cern-claude/` 挂载 `0600` Unix Socket；`--ping` 延迟从数秒级降至百毫秒级，`exec` 执行前自动触发 `mutagen project flush`，断线自动无缝回退到 `.claude-run/` 文件队列。 |
| **100% 原生官方 `cc` + 零代理风控** | 每位成员独立 Linux 账号（`0700`）与独立 Claude 登录；通过持久化 `tmux` 将官方原生 TUI 展示到本地，无任何第三方 OAuth 重放风险。 |
| **远端目录洁净 & 无侵入** | 单一代码源 `config.py` 自动维护忽略规则，远端不写入客户端 `.cern-claude.json`、`mutagen.yml` 或 `.git`；`open` 时自动探测并在需要时热更新远端 `pc-run`。 |

---

## 三、 文档与工程目录导航

- **快速上手与核心源码**：
  - [QUICKSTART.md](QUICKSTART.md) —— 3 步极速上手与驻场 15 分钟装机清单
  - [pyproject.toml](pyproject.toml) —— 标准 Python 打包配置（零外部依赖，Python `>=3.9`）
  - [src/cern_claude/cli.py](src/cern_claude/cli.py) —— 统一 CLI（核心 `setup`/`open`/`status`/`switch`/`down` + 兼容子命令）
  - [src/cern_claude/remote.py](src/cern_claude/remote.py) —— 统一 SSH/SCP 传输层与工作站探测 (`RemoteHost`)
  - [src/cern_claude/mutagen_mgr.py](src/cern_claude/mutagen_mgr.py) —— 内置托管 Mutagen 下载、安全解压与同步管理
  - [src/cern_claude/config.py](src/cern_claude/config.py) —— 项目配置、Mutagen YAML、`CLAUDE.md` 与 `.gitignore` 单一事实源
  - [src/cern_claude/remote_cli.py](src/cern_claude/remote_cli.py) —— 独立零依赖单文件 `pc-run`（CLI + 原生 stdio MCP + `--bridge` Socket Server）
  - [src/cern_claude/runner.py](src/cern_claude/runner.py) —— 本地 PC 白名单守护进程（含出站 SSH Bridge 长连接循环与 flush 钩子）
  - [tests/test_e2e.py](tests/test_e2e.py) —— 标准库自动化端到端测试（含 `AF_UNIX` Bridge 转发、MCP、安全隔离与 CLI 解析）
  - [scripts/setup-workstation.sh](scripts/setup-workstation.sh) —— Linux 工作站系统级轻量加固与 cgroups v2 隔离脚本
- **专题文档（`docs/`）**：
  1. [01 - 合规边界、账号风控与最低硬件规划](docs/01-compliance-and-hardware.md)
  2. [02 - 系统架构、低延迟通道与多用户安全隔离](docs/02-architecture-and-isolation.md)
  3. [03 - 安装部署、日常运维与排障指南](docs/03-operations-and-troubleshooting.md)
- **参考配置模板（`configs/`）**：
  - 客户端 SSH（CERN 正式版）：[configs/client/ssh_config.example](configs/client/ssh_config.example)
  - 客户端 SSH（通用测试服务器）：[configs/client/ssh_config.test-server.example](configs/client/ssh_config.test-server.example)
  - 服务端 SSH 加固：[configs/workstation/sshd_config_hardening.conf](configs/workstation/sshd_config_hardening.conf)
  - cgroups v2 隔离：[configs/workstation/systemd-cgroups-isolation.conf](configs/workstation/systemd-cgroups-isolation.conf)
  - `inotify` 内核扩容：[configs/workstation/99-cern-workstation-inotify.conf](configs/workstation/99-cern-workstation-inotify.conf)
  - Claude Code 护栏：[configs/workstation/claude-settings.example.json](configs/workstation/claude-settings.example.json)
