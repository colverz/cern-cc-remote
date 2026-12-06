# 03 - 安装部署、日常运维与排障指南

本文覆盖个人研发机日常 **5 条核心命令工作流**、**工作站管理员 15 分钟装机步骤**、**独立测试机验证方案** 以及 **高频故障排查**。

---

## 一、 远程科研成员：日常 5 条核心命令工作流

> **Windows 推荐环境**：日常高频使用建议在 **WSL2 (Ubuntu)** 内安装运行 `cern-claude`，SSH `ControlMaster` 与 Mutagen 性能最佳；原生 Windows PowerShell 也已完整支持（无 `ControlMaster` 时自动直连与建立 SSH Bridge）。

### 1. 安装套件
```bash
# 从 GitHub 直接安装（Python >= 3.9，零第三方依赖）
pip install git+https://github.com/colverz/cern-cc-remote.git

# 或本地源码可编辑安装
pip install -e . --no-build-isolation --no-deps
```

### 2. 配置 SSH 别名（一次性）
```bash
# 生成 CERN 双跳或通用测试服务器 ~/.ssh/config 模板（请替换尖括号占位符）
cern-claude ssh-config --cern   # CERN lxtunnel.cern.ch 双跳模板
cern-claude ssh-config --test   # 通用单跳测试服务器模板
```
也可直接参考模板文件：[configs/client/ssh_config.example](../configs/client/ssh_config.example) 与 [configs/client/ssh_config.test-server.example](../configs/client/ssh_config.test-server.example)。

### 3. 五大核心命令日常使用
```bash
cd ~/my-research-project

# 1) 初始化一切：托管 Mutagen 安装 + 项目配置脚手架 + 远端 pc-run & MCP 部署 (+ 可选 --login)
cern-claude setup --host test-ws --login

# 2) 一键接入：建立隧道 + 启动 Mutagen + 后台 SSH Bridge & Runner + 打开远端原生 Claude TUI
cern-claude open
# 常用参数:
#   cern-claude open --continue       # 续接上次对话
#   cern-claude open --shell          # 仅进入远端 tmux Shell，不立即启动 claude
#   cern-claude open --no-bridge      # 强制退回纯 Mutagen 文件队列
#   cern-claude open -- --resume      # 透传额外参数给远端 claude

# 3) 查看健康状态：项目同步、远端 pc-run 版本、tmux 存活与最近 Runner 日志
cern-claude status
cern-claude status --deep             # 全链路深度体检（含本地 ssh/scp/python 与远端依赖）

# 4) 从测试机一键迁移至 CERN 工作站（可选自动顺带重新部署 pc-run 与 MCP）
cern-claude switch cern-ws --deploy

# 5) 下班或清理：暂停/销毁 Mutagen 同步与关闭 SSH 主控隧道
cern-claude down
cern-claude down --terminate
```

> **分步兼容子命令**：如需单独控制某一步，仍完整保留 `install-mutagen`、`init`、`deploy`、`login`、`doctor`、`up`、`attach`、`runner` 与 `ssh-config` 子命令。需要人工逐条确认本地执行时，可在一个终端启动 `cern-claude runner --confirm`，另一个终端使用 `cern-claude open --no-runner`。

---

## 二、 驻 CERN 管理员：15 分钟工作站装机清单

1. **系统基础准备**：Ubuntu 24.04 LTS Desktop 接入办公室 CERN GPN 网线并登记 LanDB，桌面设置 5–10 分钟自动锁屏。
2. **创建 5–6 个独立科研用户**：为每位成员建立独立账号，并保证 `$HOME` 权限为 `0700`。
3. **运行系统加固与 cgroups v2 隔离脚本**（以驻场管理员账号 `zhangsan` 为例）：
   ```bash
   chmod +x scripts/setup-workstation.sh
   sudo ./scripts/setup-workstation.sh --onsite-user zhangsan
   ```
   该脚本自动配置：
   - `inotify` watch 与实例数上限（[99-cern-workstation-inotify.conf](../configs/workstation/99-cern-workstation-inotify.conf)），避免多人同时 Mutagen + IDE 报 Watch 耗尽；
   - `systemd` 用户级 cgroups v2 资源配额与驻场优先权（[systemd-cgroups-isolation.conf](../configs/workstation/systemd-cgroups-isolation.conf)）；
   - SSH 登录安全策略（[sshd_config_hardening.conf](../configs/workstation/sshd_config_hardening.conf)）。
4. **安装 `claude` CLI 与可选护栏配置**：确保工作站具备 `python3`、`tmux`、`node` (>=20) 与 `npm install -g @anthropic-ai/claude-code`。如使用自定义兼容端点或环境变量，可参考 [configs/workstation/claude-settings.example.json](../configs/workstation/claude-settings.example.json)（权限设为 `0600`）。
5. **驻场应急两条命令**：
   - 查看所有成员实时资源占用：`systemd-cgtop -n 1 --depth=2`
   - 立即清理失控的某远程用户进程组：`sudo loginctl terminate-user <username>`

---

## 三、 租用测试服务器端到端验证与自测

上线 CERN 前，建议在一台普通 Ubuntu/Debian 测试机上验证 4 项关键指标：
1. **代码端自动化单测**：
   ```bash
   python -m unittest discover -s tests -v
   ```
2. **SSH Bridge 低延迟往返 & 计算卸载**：
   - 本地终端启动 `cern-claude open --shell` 后，在远端 tmux 内执行 `pc-run --ping`（应显示 `Transport=ssh-bridge` 且延迟远低于旧文件队列）和 `pc-run pytest` / `pc-run python <脚本>`。
3. **多用户隐私与 cgroup OOM 隔离压测**：
   - 用第二个受限账号（如 `alice_test`）探测主力账号缓存：`sudo -Hu alice_test ls -la /home/<main_user>/.cache/cern-claude` 应返回 `Permission denied`。
   - 对第二账号施加小内存限额（如 `systemctl set-property user-<uid>.slice MemoryMax=512M`），触发大内存分配应仅杀死该用户测试进程（exit `137`），主力用户 `claude` 会话保持 `active`。

---

## 四、 常见问题排查

| 现象 | 原因 | 处理方法 |
| :--- | :--- | :--- |
| `pc-run --ping` 走了 `file-queue` 而非 `ssh-bridge` | 本地 `runner` 未带 `--host`、加了 `--no-bridge`、或 SSH 长连接尚未连上 | 运行 `cern-claude status --deep` 检查远端 `pc-run` 版本与 `~/.ssh/config` 免密连通；检查 `.claude-run/runner.log` |
| 本地 PC 测试时提示文件找不到或还是旧代码 | `mutagen` 会话被暂停或刚刚断线 | 运行 `cern-claude open` 或 `mutagen project resume`，并确保未使用 `--no-mutagen` |
| Windows 下执行远端脚本提示 `$'\r': command not found` | 手动上传的脚本带 CRLF 换行 | 使用 `cern-claude setup` / `deploy`（会自动在远端执行 `sed -i 's/\r$//'`） |
| 远端工作站报 `inotify watch limit reached` | 多人并发同步大工程耗尽默认 8192 上限 | 管理员执行 `sudo ./scripts/setup-workstation.sh` 应用 `99-cern-workstation-inotify.conf` |
| 国内下载托管版 Mutagen 超时 | 直连 GitHub Releases 受限 | 使用 `cern-claude setup --proxy http://127.0.0.1:<PORT>` 或 `--from-archive <离线包>` |
