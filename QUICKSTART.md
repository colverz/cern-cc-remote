# 快速上手指南（`cern-claude` v0.4.0）

只需 3 步即可完成本地托管工具安装、工作站协同脚手架部署、并打开带 **SSH Socket Bridge 低延迟本地算力卸载** 的原生远端官方 Claude Code (`cc`) TUI。

---

## 一、 远程科研成员：3 步开跑

> **Windows 提示**：日常重度开发推荐在 **WSL2 (Ubuntu)** 中安装 `cern-claude`（`ControlMaster` 与 Mutagen 最稳定）；原生 Windows PowerShell 同样完全开箱即用。

### 第 1 步：安装 `cern-claude` 与配置 SSH 别名（一次性）
```bash
# 从 GitHub 安装（零第三方依赖）
pip install git+https://github.com/colverz/cern-cc-remote.git
# 或本地可编辑安装：pip install -e . --no-build-isolation --no-deps

# 查看并追加 ~/.ssh/config 模板（请替换 <...> 占位符）
cern-claude ssh-config --test   # 测试服务器版
cern-claude ssh-config --cern   # CERN lxtunnel.cern.ch 双跳正式版
```
同时登录个人 Claude 网页端 -> **Settings -> Privacy** -> 关闭 **Help improve Claude**。

### 第 2 步：一站式初始化与部署 (`setup`)
```bash
cd ~/my-research-project

# 自动安装托管 Mutagen + 生成项目脚手架 + 推送 pc-run & 注册 MCP + 可选 --login 登录 Claude
cern-claude setup --host test-ws --login
```
> 若国内直连 GitHub 下载 Mutagen 较慢，可附加 `--proxy http://127.0.0.1:<PORT>` 或 `--from-archive <离线包>`。

### 第 3 步：一键进入远端原生 `cc` TUI (`open`)
```bash
# 建隧道 + 启 Mutagen + 后台启动 SSH Bridge & Runner + 自动打开远端持久化 tmux 中的原生 claude TUI
cern-claude open
```
常用配套操作：
```bash
cern-claude open --continue       # 续接上次远端 Claude 对话
cern-claude open --shell          # 仅进入远端 tmux 命令行（不自动启动 claude）
cern-claude open -- --resume      # 向远端 claude 透传额外参数
cern-claude status                # 查看 Mutagen 同步、pc-run 版本、tmux 与 Runner 状态
cern-claude status --deep         # 全链路深度体检（替代旧 doctor）
cern-claude down                  # 暂停同步并收尾（加 --terminate 彻底销毁会话）
```

> 离开或按 `Ctrl+B` 再按 `D` 脱离 `tmux` 后，后台 `local-runner` 会安全退出而远端 `tmux` 现场保留；需要手动逐条确认本地执行时，可在一个终端跑 `cern-claude runner --confirm`，另一个终端用 `cern-claude open --no-runner`。

---

## 二、 测试完毕，一键切回 CERN 工作站

```bash
cern-claude down --terminate
cern-claude switch cern-ws --deploy
cern-claude login
cern-claude open
```

---

## 三、 驻 CERN 管理员：15 分钟装机清单

1. **硬件与网络**：推荐 **Ubuntu 24.04 LTS Desktop / 32GB RAM / 6–8 核 iGPU / 1TB NVMe**（底线 16GB RAM）；接 **CERN GPN** 网线并登记 **LanDB**，开启 5–10 分钟桌面自动锁屏。
2. **应用系统强化与多人隔离**（以驻场用户 `zhangsan` 为例）：
   ```bash
   chmod +x scripts/setup-workstation.sh
   sudo ./scripts/setup-workstation.sh --onsite-user zhangsan
   ```
3. **建立 5–6 个独立账号**：按 CERN 用户名建独立 `$HOME`（`0700`），安装 Node.js 20+ 与 `@anthropic-ai/claude-code`（可选放入 [configs/workstation/claude-settings.example.json](configs/workstation/claude-settings.example.json) 到 `~/.claude/settings.json`）。
4. **应急排查 2 条命令**：`systemd-cgtop -n 1 --depth=2` 与 `sudo loginctl terminate-user <username>`。
