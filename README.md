# cern-claude

**`v0.4.0` · Python `>= 3.9` · 零第三方依赖 · Linux / macOS / Windows (推荐 WSL2)**

---

## 这是干什么的？

如果你和几位科研同事（5–6 人课题组）想在 **自己的电脑** 上顺畅使用 Claude Code (`cc`)，但日常网络环境连不上官方服务、又不想冒险用容易封号的第三方 API/OAuth 中转代理，**`cern-claude`** 就是为此设计的：

它让你 **通过 SSH 直接使用架在办公室/CERN 合规网络环境下的共享 Linux 主机上的原生官方 Claude Code**：
- 你的源码自动实时同步过去，**在本地用自己熟悉的 IDE/Git 编辑和审阅代码**；
- 你的 AI 对话窗口跑在远端工作站原版官方 `claude` 里，**界面、功能、账号和官方完全一致，零中转封号风险**；
- 一旦 Claude 需要编译、跑 `pytest` 或做耗内存/用 GPU 的科研计算，**它会自动把命令发回你自己的本地电脑执行**，不会把办公室那台小配置共享主机卡死。

---

## 它是怎么做的？（三句话看懂）

1. **一人一户一账号，直接透传官方原版界面**
   工作站上每个人用自己的 Linux 账号登录后运行官方原版 `claude`（放在 `tmux` 里断网也不丢会话），我们不做任何 OAuth Token 转发或共享，**看起来和用起来都是最正常的个人用户直连行为**。
2. **只同步干净的代码文本，不弄脏工作站目录**
   工具内置并自动管理 Mutagen 双向同步，只同步源码与普通文本，主动忽略 `.git/`、大体积实验数据（`*.root`/`*.h5` 等）以及客户端自己的配置文件——远端目录保持干净，Claude 不会额外感知到冗余的协调脚手架。
3. **测试与重算力自动回流到你自己的电脑（默认亚秒级响应）**
   当你本地敲下打开命令时，套件会主动维持一条私有加密通道直连远端 `pc-run`；远端 Claude 调用测试或 `pytest` 时，本地自动刷新同步并只在安全白名单目录内运行，跑完把终端输出瞬间传回给 Claude 看（通道闪断时还能无感退回文件队列兜底）。

---

## 怎么用？（3 步上手）

> 详细图文与驻场管理员装机步骤见 [QUICKSTART.md](QUICKSTART.md)。

### 第 1 步：安装并配好 SSH（每台电脑一次）

```bash
pip install git+https://github.com/colverz/cern-cc-remote.git

# 按提示生成模板并写入自己的 ~/.ssh/config（替换尖括号里的用户名/主机地址）
cern-claude ssh-config --test   # 测试服务器用
cern-claude ssh-config --cern   # 正式 CERN lxtunnel 双跳用
```

> 顺手登录一次自己的 Claude 网页端 -> **Settings -> Privacy** -> 关闭 **Help improve Claude**。

### 第 2 步：在你的项目目录初始化（每个项目一次）

```bash
cd ~/my-research-project
cern-claude setup --host test-ws --login
```

这一条命令会自动帮你装好同步工具 Mutagen、生成本地忽略与协同配置、把远端 `pc-run` 单文件推上去并绑定 Claude 工具，最后引导你登录一次个人 Claude 账号。

### 第 3 步：每天敲这一条命令就开始写代码

```bash
cern-claude open
```

会自动完成：**启动双向同步 -> 建立算力回流通道 -> 核对远端工具版本 -> 打开工作站里原本的 Claude 对话窗口**。

其他常用日常命令：
- `cern-claude open --continue`：接回上次对话继续聊；只想进远端命令行不自动开 Claude 可加 `--shell`。
- `cern-claude status`：看当前同步是否正常、远端会话是否活着（排查问题加 `--deep`）。
- `cern-claude switch cern-ws --deploy`：测试验证完毕，一键切回 CERN 正式工作站。
- `cern-claude down`：下班暂停同步并关闭通道（加 `--terminate` 彻底销毁同步会话）。

---

## 技术细节与架构核对

以下面向架构评审、团队管理员与后续二次开发，说明各通道协议、隔离防线、实测数据及代码结构。

### 1. 总体架构与三通道数据流

```mermaid
flowchart LR
    PC["本地 PC\ncern-claude open"] -->|"1. 交互通道 ssh -t"| TMUX["远端工作站 tmux\n官方原生 claude TUI"]
    PC <-->|"2. 文件通道 Mutagen ALPHA\n忽略 .git 与客户端配置"| WS_DIR["工作站同步目录\n~/synced/project"]
    PC <-->|"3. 算力回流通道\n出站 ssh pc-run --bridge"| SOCK["私有 Unix Socket 0600\n~/.cache/cern-claude/bridge-hash.sock"]

    TMUX -->|"MCP run_on_pc / CLI pc-run"| PCRUN["~/.local/bin/pc-run\n单文件零依赖"]
    PCRUN -->|"首选低延迟通路"| SOCK
    PCRUN -.->|"Bridge 断开时自动回退"| QDIR["工作队列目录\n.claude-run/requests"]
    QDIR -.->|"Mutagen 同步回落"| RUNNER["本地 PC Runner\nshell=False / 白名单 / 路径校验"]
    SOCK --> RUNNER
    RUNNER -->|"exec 执行前自动 flush"| PC
    TMUX -->|"工作站网络直连"| CLAUDE["Anthropic Claude 官方服务\n1人1账号 + 关闭训练"]
```

- **连通探测（`pc-run --ping` / `ping_pc`）**：工作站 `pc-run` -> `0600` Unix Socket -> 出站 SSH stdin/stdout -> 本地 `runner` 内存直接返回（**跳过** Mutagen flush），往返延迟主要仅为单次 SSH RTT。
- **命令执行（`pc-run pytest ...` / `run_on_pc`）**：本地 `runner` 收到 JSON 请求后先执行 `mutagen project flush`（超时保护 10s）保证远端刚保存的代码已落盘本地，再做白名单与 `cwd` 越界检查，以 `shell=False` 执行并返回结果。
- **断线无感回退**：若禁用 Bridge（`--no-bridge`）或恰好处于 SSH 断线重连窗口，[remote_cli.py](src/cern_claude/remote_cli.py) 自动将请求写入 `.claude-run/` 文件队列经 Mutagen 往返。

### 2. CLI 命令速查表

#### 5 条核心主命令

| 命令 | 核心职责 | 常用选项 |
| :--- | :--- | :--- |
| `cern-claude setup` | 一站式安装托管 Mutagen + 生成项目配置 + 部署远端 `pc-run` 与 MCP | `--host <alias>`、`--login`、`--proxy <url>`、`--skip-deploy` |
| `cern-claude open` | 启动同步 + 后台 SSH Bridge & Runner + 自动核对热更新 `pc-run` + 进入远端原生 `claude` | `--continue`、`--shell`、`--no-bridge`、`--no-runner`、`-- <claude_args>` |
| `cern-claude status` | 查看项目配置、Mutagen 同步、远端 `pc-run` 版本、`tmux` 会话与 Runner 日志 | `--deep`（全链路体检）、`--local-only`、`--host <alias>` |
| `cern-claude switch <host>` | 一键切换目标主机别名与 `mutagen.yml` 目标（如 `test-ws` -> `cern-ws`） | `--remote-dir <dir>`、`--deploy` |
| `cern-claude down` | 暂停或销毁项目 Mutagen 同步，并清理 POSIX SSH ControlMaster | `--terminate`、`--host <alias>` |

#### 兼容与高级子命令
- **模板与诊断**：`cern-claude ssh-config --cern | --test`、`cern-claude doctor`（等价 `status --deep`）。
- **分步与高安全模式**：`install-mutagen`、`init`、`deploy`、`login`、`up`、`attach`、`runner --confirm`（每条本地执行均需 PC 终端按 `y` 人工确认）。

### 3. 安全、合规与多用户隔离核对表

| 层级 | 检查项 | 实现位置 / 配置机制 |
| :--- | :--- | :--- |
| **本地 PC 执行安全** | 禁 Shell 注入 / 路径逃逸 / 未知命令 / Windows 终端阻塞 | [runner.py](src/cern_claude/runner.py) 与 [protocol.py](src/cern_claude/protocol.py)：强制 `shell=False`、`cwd.resolve()` 根边界限制、默认白名单（`python`/`pytest`/`make`/`cmake`/`git` 等）、可选 `--confirm`、Windows `stdin=DEVNULL` + `CREATE_NO_WINDOW` |
| **同机多用户隐私隔离** | 阻止同机其他成员探测桥接 Socket 与工作目录 | [remote.py](src/cern_claude/remote.py) 与 [remote_cli.py](src/cern_claude/remote_cli.py)：`~/.cache/cern-claude` 强制 `0700`、Bridge Socket 强制 `0600`；工作站用户 `$HOME` 独立 `0700` |
| **工作站资源隔离** | 防止单人脚本 OOM 拖垮驻场桌面或他人会话 | [setup-workstation.sh](scripts/setup-workstation.sh) + [systemd-cgroups-isolation.conf](configs/workstation/systemd-cgroups-isolation.conf)：按 UID 划分 `user-<uid>.slice` 内存与进程封顶 |
| **系统与 SSH 加固** | 禁止 root/密码登录与 `inotify` Watch 耗尽 | [sshd_config_hardening.conf](configs/workstation/sshd_config_hardening.conf) + [99-cern-workstation-inotify.conf](configs/workstation/99-cern-workstation-inotify.conf) |

### 4. 实测基准与验收命令

在真实双机环境（本地 Windows 11 + 远端多用户 Ubuntu 测试工作站 `test-ws`，含第二受限账号 `alice_test`）完成实机验收：

| 验证项目 | 实测结果 |
| :--- | :--- |
| **单元测试与协议测试** | [tests/test_e2e.py](tests/test_e2e.py) 在 Windows 上 **12 通过 / 1 跳过**（`AF_UNIX` 单元测试因 Windows CPython 限制跳过，Linux/macOS CI 自动运行；且已通过远端 Linux 实机补全验证） |
| **Bridge vs 文件队列延迟** | `pc-run --ping` 经 `Transport=ssh-bridge` 往返实测 **`300 ms`**（对比 `v0.3.1` 纯 Mutagen 文件队列 `4663–5112 ms`，延迟降低约 **15 倍**） |
| **本地回流端到端执行** | `pc-run python test_calc.py` 自动 flush 后在本地完成 `Ran 2 tests in 0.000s OK`（`exit=0`, `time=0.11s`） |
| **多用户权限与 OOM 隔离** | Socket 权限 `700`/`600`，`alice_test` 探测主用户缓存返回 **`Permission denied`**；cgroups v2 压测超限仅触发涉事用户进程 `exit 137`，主用户保持 `active` |

本地核对与回归命令：

```bash
python -m unittest discover -s tests -v    # 运行完整自动化测试套件
cern-claude status --deep                  # 检查本地工具链、Mutagen、远端 pc-run 版本与 tmux
```

### 5. 项目目录与文档导航

```text
cern-claude/
├── README.md                              # 上手总览与架构核对（本文档）
├── QUICKSTART.md                          # 3 步成员上手 + 15 分钟驻场装机清单
├── pyproject.toml                         # 标准 Python 包定义 (dependencies = [])
├── .github/workflows/ci.yml               # Linux/macOS/Windows × Python 3.9/3.12 CI 校验
├── docs/
│   ├── 01-compliance-and-hardware.md      # 合规红线、账号风控原理与 32GB/16GB 硬件规划
│   ├── 02-architecture-and-isolation.md   # 三通道架构、SSH Socket Bridge 与四重安全隔离
│   └── 03-operations-and-troubleshooting.md # 成员日常运维、管理员装机与常见排障表
├── src/cern_claude/
│   ├── cli.py                             # 统一 CLI (setup / open / status / switch / down 等)
│   ├── remote.py                          # 统一 SSH/SCP 传输层与远端探测 (RemoteHost)
│   ├── runner.py                          # 本地 PC 白名单守护进程 + 出站 SSH Bridge 长连接
│   ├── remote_cli.py                      # 独立零依赖单文件 pc-run (CLI + MCP + --bridge)
│   ├── mutagen_mgr.py                     # 托管 Mutagen 下载、路径穿越校验与同步控制
│   ├── config.py                          # .cern-claude.json / mutagen.yml / CLAUDE.md 单一事实源
│   ├── protocol.py                        # 队列原子读写、路径越界拦截与默认白名单常量
│   └── ui.py                              # UTF-8 跨平台终端输出与状态表格渲染
├── configs/
│   ├── client/
│   │   ├── ssh_config.example             # CERN lxtunnel 双跳工作站 SSH 配置模板
│   │   └── ssh_config.test-server.example # 通用测试服务器 SSH 配置模板
│   └── workstation/
│       ├── claude-settings.example.json   # 远端 Claude Code 可选配置示例
│       ├── sshd_config_hardening.conf     # 服务端 SSH 安全加固片段
│       ├── systemd-cgroups-isolation.conf # systemd cgroups v2 多用户配额配置
│       └── 99-cern-workstation-inotify.conf # Linux inotify Watch/Instance 扩容参数
├── scripts/
│   └── setup-workstation.sh               # 工作站系统加固、inotify 与 cgroups 一键部署脚本
└── tests/
    └── test_e2e.py                        # 自动化端到端测试套件 (stdlib unittest)
```

- **详情文档索引**：
  - [QUICKSTART.md](QUICKSTART.md) —— 新成员 3 步开跑与 CERN 管理员 15 分钟装机清单
  - [docs/01-compliance-and-hardware.md](docs/01-compliance-and-hardware.md) —— 合规红线与硬件资源规划
  - [docs/02-architecture-and-isolation.md](docs/02-architecture-and-isolation.md) —— 三通道流转与隔离防线深度说明
  - [docs/03-operations-and-troubleshooting.md](docs/03-operations-and-troubleshooting.md) —— 实操指令、压测方案与排障 FAQ
  - [ci.yml](.github/workflows/ci.yml) —— 跨平台 CI 流水线（测试、`remote_cli.py`/`setup-workstation.sh` 纯 LF 与 JSON 校验）
