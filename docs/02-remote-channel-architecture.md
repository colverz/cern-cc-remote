# 02 - 远程接入通道与 Mutagen 传输架构

本章说明 5–6 名成员如何从国内或各地稳定、合规地连入 CERN 工作站，同时通过 **OpenSSH `ControlMaster` 单隧道复用**，让 **交互式 `tmux` / Claude Code TUI** 与 **Mutagen 双向文件同步**共用同一条加密通道。

---

## 一、 为什么用 Mutagen + 主动出站通道？

1. **防反向连接风控**：所有网络动作都由**成员本地 PC 主动出站**经 `lxtunnel.cern.ch` 连向 CERN 工作站；工作站永远不需要向境外多个不同 IP 发起反向 SSH 或挂载连接。
2. **本地编辑零卡顿 + 日内瓦直连 Claude**：代码在成员自己电脑上编辑，通过 Mutagen 毫秒级同步到工作站；Claude Code 在 CERN 本地高速读取源码并直接从日内瓦校园网连接 Anthropic 官方服务，成员本地无需直连 `claude.ai`。

```mermaid
flowchart LR
    PC["远程成员本地 PC\n(本地编辑器 + Git 仓库)"] -->|"主动出站建链\nssh -MNf cern-ws"| LXT["lxtunnel.cern.ch\n(CERN 官方跳板 + 2FA/Kerberos)"]
    LXT -->|"GPN 内网直达"| WS["Linux 工作站\n(个人同名账号: tmux + mutagen-agent)"]
    PC -.->|"复用隧道 ①: tmux + Claude TUI"| WS
    PC -.->|"复用隧道 ②: Mutagen two-way-safe"| WS
```

---

## 二、 通道选型：首选 `lxtunnel`，`eduVPN` 作补充

| 通道方案 | 适用情况 | 说明 |
| :--- | :--- | :--- |
| **`lxtunnel.cern.ch` `ProxyJump` + `ControlMaster`** | **主力首选**（macOS / Linux / Windows WSL2） | CERN 专门的隧道跳转节点，比 `lxplus` 更轻快；建好主控 Socket 后，`tmux` 与 Mutagen 自动复用，不用反复输 2FA |
| **CERN 官方 `eduVPN` + 直连工作站** | **Windows 原生环境或跨洲丢包高时的最佳补充** | 接入官方 VPN 后等价于在 CERN 内网，直接连接工作站内网地址，不需要 `ProxyJump` 与 `ControlMaster` |
| **`lxplus.cern.ch` `ProxyJump`** | 仅 `lxtunnel` 临时维护时备用 | 替换配置里的 `HostName` 即可 |

---

## 三、 跨洲链路实操与 Windows WSL2 提示

### 标准 3 步日常连接流程（macOS / Linux / WSL2）
1. **建立后台主控隧道**（完成 CERN 密码/Kerberos 与 2FA 校验）：
   ```bash
   ssh -MNf cern-ws
   ```
2. **启动 Mutagen 同步**（自动复用主控隧道，不弹二次 2FA）：
   ```bash
   mutagen project start
   ```
3. **打开工作站 `tmux` 运行 Claude Code TUI**：
   ```bash
   ssh cern-ws -t "tmux new -As claude"
   ```

> [!IMPORTANT]
> **Windows 成员务必注意**：
> Windows 10/11 原生自带 `ssh.exe` **不支持 `ControlMaster` 复用**。若直接用原生 PowerShell 跑 Mutagen，后台断线重连无法自动响应 `lxtunnel` 的 2FA 弹窗。
> - **最省心做法**：在 **WSL2 (Ubuntu)** 里运行 SSH 与 Mutagen（完全复用 [configs/client/ssh_config.example](../configs/client/ssh_config.example)）。
> - **替代做法**：若必须用原生 Windows 命令行，请先连 **CERN 官方 `eduVPN`**，再注释掉 `~/.ssh/config` 里的 `ProxyJump` 与 `ControlMaster` 行，改用私钥直连工作站。

### 断线重连恢复（1 条命令）
本地电脑休眠或跨洲网络抖动断线后，只需刷新主控隧道并唤醒 Mutagen：
```bash
ssh -MNf cern-ws && mutagen sync resume --all
```

---

## 四、 全员 1:1 准入标准

课题组 5–6 人均持有个人 **CERN 账户**，工作站严格按 CERN 用户名 **1:1 创建同名 Linux 账户**（如 CERN 账号为 `lisi`，工作站用户名即 `lisi`）。既方便全员直接利用 CERN Kerberos/SSH 映射，也保证安全审计与排查时责任清晰。
