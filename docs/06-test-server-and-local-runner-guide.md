# 06 - 本机自测与租用测试服务器全链路指南（`cern-claude` 版）

在把硬件放进 CERN 网络前，可以先在**当前自己电脑**运行自动化单测与 MCP 协议测试，再在一台**临时租用的普通 Linux 云服务器**上通过 `cern-claude` 一体化命令把软件端链路彻底跑通。

---

## 一、 零服务器：1 分钟本地全自动端到端测试

在 `f:\CERN-claude` 根目录直接运行 Python 标准库测试套件（无需服务器、无需 Mutagen、无需第三方包）：

```bash
# Windows PowerShell:
$env:PYTHONPATH="src"; python -m unittest discover -s tests -v

# Linux / macOS / WSL2:
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

测试套件 [tests/test_e2e.py](../tests/test_e2e.py) 会自动验证 6 大模块：
1. **脚手架幂等与切换**：`init` 生成合规 `mutagen.yml`/`.gitignore`/保留用户原有 `CLAUDE.md`，以及 `switch cern-ws` 一键切换目标；
2. **CLI 桥接端到端**：`--ping` 握手、正常 stdout、失败 stderr 与退出码透传、子目录 `cwd` 映射、拦截 `sudo`；
3. **原生 MCP 协议端到端**：实际拉起 `remote_cli.py --mcp` 发送 JSON-RPC 2.0 `initialize` -> `tools/list` -> `tools/call` (`ping_pc` & `run_on_pc`)；
4. **本地体检**：`cern-claude doctor --local-only` 返回健康状态；
5. **Mutagen 托管解压与安全校验**：验证平台资产匹配、`.zip`/`.tar.gz` 完整提取（含 `mutagen-agents.tar.gz`）及恶意路径穿越拦截；
6. **原生 `cc` 会话命令构建**：校验持久化 `tmux` 接管与自动拉起原版 `claude` TUI 命令正确性。

---

## 二、 租用普通 Linux 云服务器全链路联调

租一台任意支持访问 Anthropic 的轻量 Ubuntu 24.04 云服务器（2核2G 以上即可）：

### 第 1 步：本地安装 `cern-claude` 与托管 Mutagen，配好服务器 SSH
```bash
# 在 f:\CERN-claude 目录安装命令行工具（零第三方依赖）
pip install -e . --no-build-isolation --no-deps

# 一键下载托管 Mutagen（若需代理可加 --proxy http://127.0.0.1:7890）
cern-claude install-mutagen
```
参考 [configs/client/ssh_config.test-server.example](../configs/client/ssh_config.test-server.example) 在 `~/.ssh/config` 配好 `Host test-ws` 并上传公钥（`ssh-copy-id test-ws`）。在测试服务器上确保已安装 `tmux` 与 `@anthropic-ai/claude-code`。

### 第 2 步：一键初始化、部署并首次登录
```bash
cd ~/demo-research

# 1. 生成 .cern-claude.json / mutagen.yml / CLAUDE.md / .gitignore
cern-claude init --host test-ws

# 2. 自动把单文件 pc-run 推到测试服务器 ~/.local/bin/pc-run 并为 Claude 注册 MCP 工具
cern-claude deploy --register-mcp

# 3. 首次登录远端个人 Claude 账号
cern-claude login

# 4. 体检确认本地与远端全部 [OK]
cern-claude doctor
```

### 第 3 步：一条命令进入原生远端 Claude TUI
```bash
# 自动建隧道 + 启托管 Mutagen + 后台跑 local-runner + 进 tmux 拉起官方原生 claude TUI
cern-claude open
```
*(如果想把本地 Runner 日志单独开一个终端实时盯着看，或想每次运行前按 `y` 确认，可以终端 A 运行 `cern-claude up --confirm`，终端 B 运行 `cern-claude open --no-runner`。)*

进入远端原生 Claude TUI 后，做两组对比实测：
- **测试 A（Claude 自己判断不调本地 PC）**：让它给 README 加注释并明确别跑测试 -> 本地 `.claude-run/runner.log` 与 Runner 终端应完全静默。
- **测试 B（Claude 自主决定调用 `run_on_pc` / `pc-run`）**：故意写一个失败的 `pytest` 断言让它修复并验证 -> 观察 Claude 自动调用 `run_on_pc`（MCP）或 `pc-run pytest` 在你本地 PC 跑测试、看懂报错、自己修改并复测直到通过！

---

## 三、 软件链路测通后，如何 1 秒迁回 CERN 工作站？

测通之后无需改任何业务代码，只需：
```bash
cern-claude down --terminate
cern-claude switch cern-ws          # 自动改写 .cern-claude.json 与 mutagen.yml 的 beta 目标
cern-claude deploy --register-mcp   # 把 pc-run (CLI+MCP) 部署到 CERN 工作站
cern-claude login
cern-claude open
```
