# 01 - 合规边界、账号风控与最低硬件规划

本文面向 **5–6 人科研课题组**，明确 **CERN 驻场工作站 + 远程成员协同开发** 场景下的合规边界、Claude 账号风控策略以及驻场最小可用主机硬件规划。

---

## 一、 合规与风控 4 条红线

1. **禁止多人共用账号与任何 OAuth/API 代理转发**
   - 严禁搭建多租户共享登录网关、反向代理、或将个人 OAuth Token 复制分发给其他机器。
   - **正确做法**：工作站上每名成员各自登录自己的原生官方 `claude` CLI（凭据仅存于自己 Linux 用户的 `~/.claude/`，权限 `0700`）。本套件通过 SSH 隧道直接将远端官方原生 TUI 展示到本地终端，**100% 零代理转发**。
2. **个人 Claude 账号关闭模型训练共享**
   - 每位成员登录 Claude Web 端后进入 **Settings -> Privacy**，关闭 **Help improve Claude**，防止课题组未发表代码与内部数据被用于模型训练。
3. **只同步源码与轻量配置，禁止向工作站回传敏感或大体积数据**
   - `mutagen.yml` 默认仅同步源码与项目文本，自动忽略 `.git/`、`.cern-claude.json`、`mutagen.yml`、`mutagen.yml.lock`、`*.root`、`*.h5`、数据集目录与构建产物。
   - 工作站仅作为科研对话与轻量编辑节点，大型测试/编译/GPU 任务由本地 `local-runner` 在成员自己的 PC 上完成。
4. **CERN 网络与办公主机准入合规**
   - 驻场 Linux 主机接入 CERN GPN 有线网络并由负责人登记 **LanDB**，开启 5–10 分钟桌面自动锁屏。
   - 严禁配置无需认证的裸公网端口映射；远程接入统一经个人账号 SSH（测试期直连或正式期经 `lxtunnel.cern.ch` Bastion）。

---

## 二、 为什么「远端原生 TUI + 本地算力回流」安全且不易触发风控

| 方案对比 | 在个人 PC 跑 `cc` 改远端 | 第三方 API/OAuth 中转 | `cern-claude` v0.4 方案 |
| :--- | :--- | :--- | :--- |
| Claude CLI 实际运行位置 | 远程成员网络（可能频繁变更出口或代理） | 第三方/团队自建中转服务器 | **工作站本地网络原生官方 `claude` CLI** |
| 账号关联性 | 受本地网络波动影响 | 多人/异地复用极易封号 | **1 人 1 Linux 账号 1 Claude 账号，IP/UA 稳定** |
| TUI 新特性保留 | 本地完整但环境隔离 | 部分封装会丢失原生 `/plan` 等 | **100% 原生官方 TUI**（基于持久化 `tmux` 透传） |
| 工作站目录洁净度 | 需远端挂盘或反复 scp | 同右 | **忽略 `.cern-claude.json` / `mutagen.yml` / `.git`，对 Agent 零侵入** |

---

## 三、 驻 CERN 工作站：最小可用硬件与系统规划（5–6 人）

由于重型测试（`pytest`、C++ 编译、ROOT 拟合、本地 GPU 推理）通过 `pc-run` 回流到每个成员自己的 PC，**驻场工作站只承担 1 名驻场人员桌面 + 5–6 个并发 Node/Claude TUI 会话 + Mutagen 增量文件监听**，硬件要求极低：

| 档位 | CPU | 内存 (RAM) | 磁盘 | 系统与桌面 | 说明 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **推荐最小配置** | **6–8 核 iGPU** (如 Intel Core i5 / Ryzen 5 Mini-PC) | **32 GB** DDR4/DDR5 | **1 TB NVMe SSD** | Ubuntu 24.04 LTS Desktop (Xorg/Wayland) | 6 人同时在线毫无压力，驻场桌面极流畅 |
| **极限底线配置** | 4 核 8 线程 + 核显 | **16 GB** (需配合 ≥8 GB Swap) | 512 GB SSD | Ubuntu 24.04 LTS + XFCE/GNOME | 配合 `setup-workstation.sh` 严格限制单人内存配额 |

### 多人内存配额建议（由 [scripts/setup-workstation.sh](../scripts/setup-workstation.sh) 自动应用）

- **驻场主力用户（`--onsite-user`）**：保留桌面与 IDE 余量，`MemoryHigh=12G`、`MemoryMax=16G`、`CPUWeight=150`。
- **远程 SSH 协同用户（其余 4–5 人）**：每户默认 `MemoryHigh=1.5G`、`MemoryMax=2G`、`MemorySwapMax=512M`、`TasksMax=256`、`CPUWeight=60`，防止某人误启动失控脚本把整机 OOM 卡死。
