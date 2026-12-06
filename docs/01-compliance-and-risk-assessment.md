# 01 - 合规边界与小团队 4 条红线

5–6 人小课题组在 CERN 网络放一台自有 Linux 工作站、全员使用各自 CERN 账户与各自个人 Claude 账号——这已经是最干净、最不容易踩雷的组合。因此本篇把复杂的组织规范提炼为**“必须守住的 4 条红线”**和**“无需过度折腾的 3 项放宽”**。

---

## 一、 5–6 人小团队必须守住的 4 条红线

### 1. 不私搭内网穿透与反向通道（CERN OC5 网络红线）
- 工作站接在 CERN **GPN**（普通办公网）后，外部无法直接连入 `22` 端口。
- **合规做法**：全员统一通过 CERN 官方跳板 **`lxtunnel.cern.ch`**（或 `lxplus.cern.ch`、`eduVPN`）+ 2FA 连入，并在 CERN **LanDB** 登记设备负责人。
- **绝对禁止**：在工作站安装 FRP、ngrok、Cloudflare Tunnel、Tailscale/ZeroTier 出口节点，或在 `sshd` 开启 `-R` 远程反向端口转发。一旦被 CERN Computer Security 扫到绕过防火墙，可能直接断掉工位网口。

### 2. 不共享 CERN 账户与 Linux 系统用户名（CERN IAA 身份红线）
- 既然全员都已经有个人 CERN 账户，工作站上直接按 CERN 用户名 **1:1 建好各自的 Linux 账户**（如 `zhangsan`），家目录权限 `chmod 700`。
- 严禁 5–6 个人共用同一个 Linux 账号登录或共用同一个 `~/synced` 目录（既无法溯源操作责任人，也会把彼此 `~/.claude` 登录态搞混）。

### 3. 个人 Claude 账号必须关闭模型训练（Privacy Opt-out）
- 全员采用**一人一个个人 Claude 官方账号**，彻底消除了“多人合买 Pro/Max 账号触发风控封号”的风险。
- 因为个人账号适用 **Consumer Terms**，全员务必在 Claude 网页端 **Settings -> Privacy** 中**关闭“Help improve Claude（允许数据用于模型训练）”**。
- 涉及 LHC 实验合作组未公开的 Internal Notes 或受控数据（Blinded Data）时，依然禁止直接全文投喂个人消费版账号。

### 4. 不依赖工作站物理休眠，且保留屏幕锁屏（OC5 物理端点红线）
- 机器不能自动睡死（否则远程 SSH 与 Mutagen 全断），但驻场人员离开座位时物理桌面必须能自动锁屏（5~10 分钟空闲锁屏），防止旁人直接触碰已登录桌面与凭据。

---

## 二、 可以主动放宽、无需过度折腾的 3 项运维

针对 5–6 人仅用 Claude Code 的小团队，以下企业级重运维**没有必要上**：
1. **不需要部署集中身份服务器（LDAP/FreeIPA）与外部审计数据库**：6 个本地 Linux 账号用 `adduser` 1 分钟建完即可。
2. **不需要做复杂的 XFS/ext4 硬磁盘配额**：只要全员在 Mutagen 中保留了 `.git` 和大文件忽略规则，偶尔用 `du -sh /home/*` 看一眼即可。
3. **不需要对 `sshd` 一开始就全关密码登录或配复杂 Fail2ban**：初期可保留个人密码/Kerberos + 2FA（经 `lxtunnel` 内网跳板接入本身已隔离外网扫描），等大家把 Ed25519 公钥配熟后再按需关闭密码认证，避免初期运维失误把自己锁在外面。

---

## 三、 高风险禁区速查表

| 做法 | 风险 | 极简替代 |
| :--- | :--- | :--- |
| 开 FRP / Tailscale 出口 / `ssh -R` 让外部直连工作站 | 违反 CERN OC5，可能被断网 | 经 `lxtunnel.cern.ch` 做 SSH `ProxyJump` |
| 个人 Claude 账号不关“模型训练”开关直接传科研代码 | 代码片段可能进入消费端训练池 | 每人进 Privacy 设置关闭训练开关 |
| 在受限地区用浏览器开 `claude.ai/code` 接管 `claude remote-control` | 浏览器跨区易风控，且绕过 CERN 2FA | 统一用 `SSH + tmux` 操作工作站原生 `claude` TUI |
| 5–6 人共用一个 Linux 用户名 | 登录态覆盖、文件冲突、出事无法定位 | 一人一个同名 Linux 账号（`0700`） |
