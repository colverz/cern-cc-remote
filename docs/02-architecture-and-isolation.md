# 02 - 系统架构、低延迟通道与多用户安全隔离

`cern-claude` v0.4 采用 **「全双工三通道分离 + 零反向端口开放」** 架构，在不要求工作站向公网开放任何额外监听端口的前提下，同时实现 **原生官版 TUI 体验**、**毫秒级本地算力调度** 与 **严格的 Linux 多用户隔离**。

---

## 一、 总体架构图

```mermaid
flowchart LR
    PC["本地 PC (Windows / macOS / Linux)\ncern-claude open"] -->|"1. 交互通道: ssh -t (Ctrl+B D 保持会话)\n2. 同步通道: Mutagen ALPHA (忽略 .git/配置)\n3. 算力通道: 主动出站 ssh <host> pc-run --bridge"| SSH["SSH 加密隧道\n(测试直连 / CERN lxtunnel.cern.ch)"]

    SSH --> TMUX["远端持久化 tmux 会话\n原生官方 claude TUI"]
    TMUX -->|"MCP (run_on_pc / ping_pc)\n或 CLI (pc-run <cmd>)"| PCRUN["~/.local/bin/pc-run\n(单文件零依赖)"]

    PCRUN -->|"首选 (<200ms): 0600 Unix Socket\n~/.cache/cern-claude/bridge-<hash>.sock"| SSH
    PCRUN -.->|"断线透明回退:\n.claude-run/ 文件队列"| MUT["Mutagen 双向增量同步"]
    MUT --> RUNNER["本地 PC local-runner\nshell=False / 路径越界拦截 / 白名单 / --confirm"]
    SSH --> RUNNER
    RUNNER -->|"exec 前自动调用\nmutagen project flush"| MUT
```

---

## 二、 为什么 v0.4 引入 SSH Unix Socket Bridge

在旧架构中，`pc-run` 把请求 JSON 写入 `.claude-run/requests/`，等待 Mutagen 同步到本地 PC，本地 `local-runner` 执行完写回 `results/` 再等 Mutagen 同步回远端。单次空载 `--ping` 延迟通常在 **1.5–5 秒**。

v0.4 的 **混合双通道桥接**彻底消除了轮询与同步等待：

1. **快速通道（Outbound SSH Stdio <-> Unix Domain Socket Bridge）**：
   - 本地 `cern-claude open`（或 `cern-claude runner`）启动后台线程，主动向工作站发起一条出站长连接：`ssh -o BatchMode=yes -o ServerAliveInterval=30 <host> pc-run --bridge --root <remote_dir>`。
   - 远端 `pc-run --bridge` 在当前用户私有目录创建 `0600` 权限的 Unix Domain Socket（位于 `~/.cache/cern-claude/bridge-<sha256[:12]>.sock`，父目录权限 `0700`）。
   - 当远端 Claude Code 调用 `pc-run --ping` 或 MCP 工具 `run_on_pc` 时，请求直接走本地内存 Socket -> SSH 标准输入输出通道直达本地 PC，**`--ping` 往返延迟通常压缩至几百毫秒级别**（主要仅为 SSH RTT）。
   - 对于实际执行命令（`type == "exec"`），本地 `runner` 在启动本地子进程前会先自动执行一次 `mutagen project flush`（超时保护 10s），确保远端刚刚编辑的代码**百分百已落盘到本地 PC** 再测试；而对 `ping` 则直接跳过 flush 以保持极限响应速度。
2. **高可用自动回退（`.claude-run/` 文件队列）**：
   - 如果用户指定了 `--no-bridge`，或者在 `ssh` 闪断重连窗口期内执行了 `pc-run`，`pc-run` 检测到 Socket 不可用时会**无感回退**到 `.claude-run/` Mutagen 队列，业务永不中断。
3. **跨平台无 `select` 阻塞实现**：
   - `remote_cli.py --bridge` 在远端用独立读取线程接收 stdin 响应并安全退出，避免依赖平台特定的 pipe `select()`，因此连本机 Windows Python 单元测试也能完整覆盖 `AF_UNIX` Bridge 端到端链路。

---

## 三、 四重安全与隔离防线

### 1. 本地 PC 执行防线（`runner.py` / `protocol.py`）
- **绝不启用 Shell**：所有命令均通过 `subprocess.run(..., shell=False)` 启动，拒绝任何 `cmd; rm -rf /` 或管道注入。
- **严格工作目录越界检查**：所有 `cwd` 必须经过 `.resolve()` 校验并严格处于项目根目录之内，拒绝 `../` 逃逸。
- **默认白名单制**：默认仅放行 `python`、`python3`、`pytest`、`make`、`cmake`、`ninja`、`ctest`、`cargo`、`go`、`npm`、`pnpm`、`git`、`ls`、`cat`（可通过 `.cern-claude.json` 的 `"allow"` 或 `--allow` 按需扩展）。
- **人工确认模式（`--confirm`）**：需要高安全审计时，可启动 `cern-claude runner --confirm`，每条本地指令执行前均需用户在 PC 终端输入 `y` 确认。

### 2. 工作站端多用户隔离防线（`setup-workstation.sh` & Socket `0700/0600`）
- **Linux Home 与缓存目录隐私隔离**：每个科研成员拥有独立 Linux 账号（如 `chmod 700 /home/<user>`）。同时 `pc-run --bridge` 所在目录 `~/.cache/cern-claude` 强制 `0700`，Socket 文件强制 `0600`——同机其他账号连列出或探测该 Socket 都会收到 `Permission denied`。
- **systemd cgroups v2 资源封顶**：[configs/workstation/systemd-cgroups-isolation.conf](../configs/workstation/systemd-cgroups-isolation.conf) 按 UID 隔离各用户的 `user-<uid>.slice`，单一用户内存泄露会触发其自身 slice 内 OOM Kill（退出码 `137`），不会影响驻场桌面和其他成员会话。
- **SSH 协议加固**：[configs/workstation/sshd_config_hardening.conf](../configs/workstation/sshd_config_hardening.conf) 禁用 root 登录与密码登录，并收敛隧道权限。

### 3. 对工作站项目目录零污染
`config.py` 自动生成的 `mutagen.yml` 采用结构化 `ignore.paths`，主动忽略 `/mutagen.yml`、`/mutagen.yml.lock`、`/.cern-claude.json`、`/.git` 等客户端本地协调文件，保持远端工作站目录整洁且与本地 Git 历史解耦。
