# cern-claude

**`v0.4.0` · Python `>= 3.9` · 零第三方依赖 · Linux / macOS / Windows (推荐 WSL2)**

面向 **5–6 人科研课题组** 的远程 Claude Code (`cc`) 协同工作流套件：**远端工作站原生运行官方原版 `claude` TUI（零 OAuth 代理与账号风控）+ 内置托管 Mutagen 轻量源码同步 + 基于出站 SSH 私有 Unix Domain Socket Bridge 的低延迟本地算力回流（自动回退 `.claude-run/` 队列）**。

```bash
pip install git+https://github.com/colverz/cern-cc-remote.git
cern-claude setup --host test-ws --login   # 一次完成：安装托管 Mutagen + 生成脚手架 + 部署 pc-run/MCP
cern-claude open                           # 日常使用：建隧道 + 启同步 + 开 SSH Bridge + 进原生远端 cc TUI
```

---

## 一、 设计目标与风控边界（核对清单）

| 核对维度 | 本方案实现机制 | 要达到的效果 |
| :--- | :--- | :--- |
| **账号合规与风控** | 每位成员各自登录远端个人 Linux 账号下的官方原版 `claude` CLI；通过 SSH 透传 `tmux` 会话；要求个人 Web 端关闭 *Help improve Claude* | **零 OAuth 中转、零多租户 Token 共享**，100% 原生官方 TUI 与 IP/UA 一致性 |
| **工作站目录洁净** | 由 [config.py](src/cern_claude/config.py) 统一维护忽略规则，仅双向同步源码与必要文本，主动忽略 `.git/`、`.cern-claude.json`、`mutagen.yml` | 工作站目录无客户端工程脚手架残留，对远程 `claude` 感知透明、无侵入 |
| **低延迟算力卸载** | `runner` 主动建立出站长连接 `ssh <host> pc-run --bridge`，在远端挂载 `0600` Unix Socket；`exec` 前自动 `mutagen project flush` | `--ping` 实测 **~300 ms**；编译/测试/`pytest`/GPU 任务安全回流本地 PC 执行 |
| **小硬件多人共存** | 按驻场主力 vs 远程 SSH 成员配置 `systemd` cgroups v2 资源配额，并扩容 `inotify` 上限 | **32 GB / 6–8 核 Mini-PC**（底线 16 GB）即可稳定支撑 5–6 人并发协同与驻场桌面 |

---

## 二、 总体架构与三通道数据流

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

### 请求流转对比（`ping` vs `exec`）
- **连通探测 (`pc-run --ping` / `ping_pc`)**：工作站 `pc-run` -> `0600` Unix Socket -> 出站 SSH stdin/stdout -> 本地 `runner` 内存直接响应（**跳过** Mutagen flush），往返延迟主要仅为一次 SSH RTT。
- **命令执行 (`pc-run pytest ...` / `run_on_pc`)**：本地 `runner` 收到 JSON 请求后先执行 `mutagen project flush`（超时保护 10s）确保远端刚编辑的代码已落盘本地，再校验命令白名单与目录边界并以 `shell=False` 执行，结果单行 JSON 原路返回远端 Claude。
- **断线高可用**：若本地禁用 Bridge（`--no-bridge`）或处于 SSH 重连窗口，[remote_cli.py](src/cern_claude/remote_cli.py) 自动无感降级为 `.claude-run/` 文件队列。

---

## 三、 CLI 命令速查表

### 5 条核心主命令

| 命令 | 核心职责 | 常用选项 |
| :--- | :--- | :--- |
| `cern-claude setup` | 一站式安装托管 Mutagen + 生成项目配置 + 部署远端 `pc-run` 与 MCP | `--host <alias>`、`--login`、`--proxy <url>`、`--skip-deploy` |
| `cern-claude open` | 启动同步 + 后台 SSH Bridge & Runner + 自动核对热更新 `pc-run` + 进入远端原生 `claude` | `--continue`、`--shell`、`--no-bridge`、`--no-runner`、`-- <claude_args>` |
| `cern-claude status` | 查看项目配置、Mutagen 同步、远端 `pc-run` 版本、`tmux` 会话与 Runner 日志 | `--deep`（全链路体检）、`--local-only`、`--host <alias>` |
| `cern-claude switch <host>` | 一键切换目标主机别名与 `mutagen.yml` 目标（如 `test-ws` -> `cern-ws`） | `--remote-dir <dir>`、`--deploy` |
| `cern-claude down` | 暂停或销毁项目 Mutagen 同步，并清理 POSIX SSH ControlMaster | `--terminate`、`--host <alias>` |

### 兼容与高级子命令
- **独立诊断与模板**：`cern-claude ssh-config --cern | --test`（输出 `~/.ssh/config` 模板）、`cern-claude doctor`（等价 `status --deep`）。
- **分步与高安全模式**：`install-mutagen`、`init`、`deploy`、`login`、`up`、`attach`、`runner --confirm`（每条本地执行均需 PC 终端按 `y` 人工确认）。

---

## 四、 安全与多用户隔离核对表

| 层级 | 检查项 | 实现位置 / 配置机制 |
| :--- | :--- | :--- |
| **本地 PC 执行安全** | 禁 Shell 注入 / 路径逃逸 / 未知命令 | [runner.py](src/cern_claude/runner.py) 与 [protocol.py](src/cern_claude/protocol.py)：强制 `shell=False`、`cwd.resolve()` 根边界限制、默认白名单（`python`/`pytest`/`make`/`cmake`/`git` 等）、可选 `--confirm`、Windows `stdin=DEVNULL` + `CREATE_NO_WINDOW` |
| **同机多用户隐私隔离** | 阻止同机其他成员探测桥接 Socket 与工作目录 | [remote.py](src/cern_claude/remote.py) 与 [remote_cli.py](src/cern_claude/remote_cli.py)：`~/.cache/cern-claude` 强制 `0700`、Bridge Socket 强制 `0600`；工作站用户 `$HOME` 独立 `0700` |
| **工作站资源隔离** | 防止单人脚本 OOM 拖垮驻场桌面或他人会话 | [setup-workstation.sh](scripts/setup-workstation.sh) + [systemd-cgroups-isolation.conf](configs/workstation/systemd-cgroups-isolation.conf)：按 UID 划分 `user-<uid>.slice` 内存与进程封顶 |
| **系统与 SSH 加固** | 禁止 root/密码登录与 `inotify` Watch 耗尽 | [sshd_config_hardening.conf](configs/workstation/sshd_config_hardening.conf) + [99-cern-workstation-inotify.conf](configs/workstation/99-cern-workstation-inotify.conf) |

---

## 五、 实测基准与验收命令

在真实双机环境（本地 Windows 11 + 远端多用户 Ubuntu 测试工作站 `test-ws`，含第二受限账号 `alice_test`）完成实机验收：

| 验证项目 | 实测结果 |
| :--- | :--- |
| **单元测试与协议测试** | [tests/test_e2e.py](tests/test_e2e.py) 在 Windows 上 **12 通过 / 1 跳过**（`AF_UNIX` 单元测试因 Windows CPython 限制跳过，Linux/macOS CI 自动运行；且已通过远端 Linux 实机补全验证） |
| **Bridge vs 文件队列延迟** | `pc-run --ping` 经 `Transport=ssh-bridge` 往返实测 **`300 ms`**（对比 `v0.3.1` 纯 Mutagen 文件队列 `4663–5112 ms`，延迟降低约 **15 倍**） |
| **本地回流端到端执行** | `pc-run python test_calc.py` 自动 flush 后在本地完成 `Ran 2 tests in 0.000s OK`（`exit=0`, `time=0.11s`） |
| **多用户权限与 OOM 隔离** | Socket 权限 `700`/`600`，`alice_test` 探测主用户缓存返回 **`Permission denied`**；cgroups v2 压测超限仅触发涉事用户进程 `exit 137`，主用户保持 `active` |

本地核对与回归常用命令：

```bash
python -m unittest discover -s tests -v    # 运行完整自动化测试套件
cern-claude status --deep                  # 检查本地工具链、Mutagen、远端 pc-run 版本与 tmux
```

---

## 六、 项目目录与文档导航

```text
cern-claude/
├── README.md                              # 架构总览与评审核对入口（本文档）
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
