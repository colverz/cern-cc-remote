# 05 - 最低配置硬件规划与极简部署运维指南

既然已明确**课题组仅 5–6 人，且工作站只用作 Claude Code 科研 + 驻 CERN 人员日常图形桌面**（不跑重型 CUDA 训练、不跑大规模物理仿真），完全不需要购买昂贵的双路 Xeon 或 128GB 高配机器，也不需要堆砌企业级重运维。

---

## 一、 5–6 人“仅用 Claude”资源账本与最低配置

### 实际内存开销拆解
工作站平时常驻负载非常轻：
- **Ubuntu GNOME 图形桌面 + 驻场浏览器/编辑器**：约 `4GB ~ 8GB`
- **单个远程用户的 `tmux` + `claude` CLI + `mutagen-agent`**：常态仅约 `300MB ~ 600MB`（若 Claude 调用 Python/pytest 跑轻量测试，瞬间峰值约 `1.5GB ~ 3GB`）
- **5–6 人并发峰值估算**：即便 4~5 位远程成员同时在线跑轻量脚本，远程总占用通常也在 `10GB ~ 15GB` 以内。

### 两档最低硬件采购方案（推荐小型 Mini-PC / 入门桌面主机）

| 配置项 | 推荐最低省心配置（最划算，强烈建议） | 绝对底线配置（预算极度受限时） |
| :--- | :--- | :--- |
| **主机形态** | 商用 Mini-PC（如 Lenovo ThinkCentre Tiny / Dell OptiPlex Micro / 华硕 NUC）或普通办公台式机 | 入门办公桌面机 / Mini-PC |
| **CPU** | **6~8 核带核显 x86_64**（如 Intel i5/Ultra 5 或 AMD Ryzen 5/7），**无需独立显卡** | 4~6 核带核显 x86_64 |
| **内存** | **32GB DDR4/DDR5**（足够 6 人同时在线不卡顿，给驻场留足余量） | **16GB**（**必须额外配置 8GB~16GB Swap**，且并发建议控制在 2~3 人） |
| **硬盘** | **1TB NVMe SSD**（至少 512GB，系统 + 6 人同步代码库绰绰有余） | 512GB NVMe SSD |
| **网络与显示** | 板载有线千兆网卡（直插办公室 GPN） + HDMI/DP 接驻场显示器 | 有线千兆网卡 + HDMI/DP |
| **为何不选 Mac** | 同等 **32GB 内存**下 Linux 办公主机价格不到 Mac 一半，且自带 `cgroups v2` 硬隔离，完全不担心 32GB 被某个人吃满卡死驻场桌面，也没有 SSH Keychain 锁死坑。 | 16GB Mac 极易因内存高压触发 Jetsam 杀掉驻场 GUI 应用，不建议选 16GB Mac。 |

---

## 二、 操作系统选择（Linux）

因为本机**只用作 Claude Code（不强依赖 CVMFS / ROOT 等传统高能物理全套框架）**：
- **首选：Ubuntu 24.04 LTS Desktop**
  - GNOME 桌面与常见显示器/键鼠驱动开箱即用；Node.js、Claude Code CLI、`tmux` 安装极简，社区问题排查最省心。
- **备选：AlmaLinux 9 Workstation (GNOME)**
  - 仅在驻 CERN 管理员更习惯 RHEL/CERN IT 标准化体系、或未来顺带想挂载 CERN EOS/CVMFS 时选用。

---

## 三、 5–6 人小团队“什么该做、什么不用折腾”

| 类别 | 务必做（高收益、5 分钟搞定） | 主动砍掉（不折腾、避免过度运维） |
| :--- | :--- | :--- |
| **网络合规** | LanDB 登记、走 `lxtunnel` / `eduVPN` + 2FA、禁 `-R` 反向转发 | 不折腾复杂动态端口敲门或自建双活跳板 |
| **账号安全** | 1:1 按 CERN 用户名建号（家目录 `0700`）、各自关掉 Claude 模型训练 | 不上 LDAP/FreeIPA 集中身份服务器，6 个本地账号 `adduser` 即可 |
| **驻场隔离** | `systemd` cgroups v2 单人内存封顶 `6G` + `inotify` 扩容 + 禁休眠保锁屏 | **不做** XFS/ext4 复杂磁盘配额，靠 `mutagen.yml` 过滤大文件即可 |
| **AI 护栏** | `claude-settings.example.json` 精简核心规则（禁读密钥、禁 `sudo`/`rm -rf /`） | **不部署** Docker / LiteLLM / Open WebUI / 数据库监控栈 |

---

## 四、 极简日常维护（驻场只需记住 3 条命令）

1. **查看是谁吃光了 CPU 或内存**：
   ```bash
   systemd-cgtop -n 1 --depth=2
   ```
2. **检查是不是有人误把大文件同步进了工作站 `/home`**：
   ```bash
   sudo du -sh /home/* | sort -h
   ```
3. **有人脚本卡死、立即掐断该远程用户的全部进程（不影响驻场桌面）**：
   ```bash
   sudo loginctl terminate-user <username>
   ```
