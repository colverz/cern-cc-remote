# 快速上手指南（`cern-claude` v0.3.1 整合版）

无论是先在**租用的测试服务器**上联调，还是正式接入 **CERN 5–6 人 Linux 最低配置工作站**，只需安装 `cern-claude` 后按下面 4 步即可直接把远端原生官方 Claude Code (`cc`) TUI 展示到本地终端并联动 Mutagen 与本地 PC 算力。

---

## 一、 本地 PC 安装与 4 步开跑（远程科研成员）

> **Windows 提示**：建议在 **WSL2 (Ubuntu)** 内安装并运行 `cern-claude`，SSH `ControlMaster` 与 Mutagen 最稳定。

### 第 1 步：安装 `cern-claude` 与托管 Mutagen（一次性）
```bash
# 方式 A：直接从 GitHub 一键安装（零第三方依赖）
pip install git+https://github.com/colverz/cern-cc-remote.git
# 方式 B：本地克隆仓库可编辑安装
# pip install -e . --no-build-isolation --no-deps

# 一键下载托管版 Mutagen 到 ~/.cern-claude/bin/（国内可加 --proxy http://127.0.0.1:7890）
cern-claude install-mutagen
```
同时请登录自己 Claude 账号网页端 -> **Settings -> Privacy** -> 关闭 **Help improve Claude**。

### 第 2 步：配好 SSH 别名
- **测试服务器阶段**：参考 [configs/client/ssh_config.test-server.example](configs/client/ssh_config.test-server.example) 配好 `Host test-ws` 并上传公钥。
- **正式 CERN 阶段**：参考 [configs/client/ssh_config.example](configs/client/ssh_config.example) 配好 `Host cern-ws`（经 `lxtunnel.cern.ch` 跳板）。

### 第 3 步：初始化项目、部署远端工具并首次登录
```bash
cd ~/my-research-project

# 1. 生成 .cern-claude.json / mutagen.yml / CLAUDE.md / .gitignore
cern-claude init --host test-ws

# 2. 免 sudo 推单文件 pc-run 至远端 ~/.local/bin/pc-run，并注册 Claude 原生 MCP 工具
cern-claude deploy --register-mcp

# 3. 首次交互登录远端个人 Claude 账号
cern-claude login

# 4. 全链路体检（确认全部绿灯 [OK]）
cern-claude doctor
```

### 第 4 步：一条命令进入原生远端 `cc` TUI
```bash
# 自动建隧道 + 启托管 Mutagen + 后台跑 local-runner + 进入远端 tmux 并自动拉起官方原版 claude TUI
cern-claude open

# 若希望下次直接续接上一段对话或透传任意参数给远端 claude：
cern-claude open --continue
cern-claude open -- --resume

# 随时查看 Mutagen 状态、远端 tmux 存活情况与最近 Runner 日志：
cern-claude status
```
> 退出 TUI 或断开终端后，后台 `local-runner` 会自动清理；远端 `tmux` 会话保留现场，下次运行 `cern-claude open` 瞬间无缝接回。需要查看或人工确认本地执行时，也可在一个终端运行 `cern-claude up --confirm`，另一个终端运行 `cern-claude open --no-runner`。

---

## 二、 测试完成后，1 秒切回 CERN 工作站

```bash
cern-claude down --terminate
cern-claude switch cern-ws
cern-claude deploy --register-mcp
cern-claude login
cern-claude open
```

---

## 三、 驻 CERN 管理员：15 分钟装机清单（正式迁移 CERN 时）

1. 在 Linux 办公主机（推荐 **Ubuntu 24.04 LTS Desktop / 32GB 内存 / 6~8 核带核显 / 1TB NVMe**）接好办公室 **CERN GPN** 网线并登记 **LanDB**，桌面设置开启 5~10 分钟自动锁屏。
2. 运行系统轻量初始化脚本（以驻场用户 `zhangsan` 为例）：
   ```bash
   chmod +x scripts/setup-workstation.sh
   sudo ./scripts/setup-workstation.sh --onsite-user zhangsan
   ```
3. 按 CERN 用户名 1:1 创建 5–6 个独立账号（`0700`）并安装 Node.js 20+、`@anthropic-ai/claude-code`（可选放入 [configs/workstation/claude-settings.example.json](configs/workstation/claude-settings.example.json) 至各自 `~/.claude/settings.json`）。
4. 驻场发现机器异常卡顿只需 2 条命令：`systemd-cgtop -n 1 --depth=2` 和 `sudo loginctl terminate-user <username>`。
