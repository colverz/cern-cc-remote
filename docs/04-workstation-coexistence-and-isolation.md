# 04 - 最低配置 Linux 桌面驻场共存与隔离方案

因为工作站按**最低够用配置（推荐 32GB 内存 / 6~8 核带核显，预算紧底线 16GB+Swap）**规划，且必须留出流畅的物理图形桌面给驻 CERN 本地人员，所以隔离策略的原则是：**花 2 分钟用好 Linux 内核自带的 `cgroups v2` 和 `inotify` 扩容，不搞重型复杂运维，却能死守驻场桌面不卡死的底线**。

---

## 一、 物理桌面与远程无头自然分工

- **驻 CERN 本地人员**：独占物理显示器 `:0` GNOME 桌面，日常打开浏览器、编辑器或本地科研界面，享有最高 CPU 与磁盘 I/O 调度权重。
- **5–6 名远程成员**：统一通过 SSH + `tmux` + Claude Code TUI 无头工作，禁止接管 `:0` 物理屏幕；每人独立同名 Linux 账号，家目录权限 `0700`。

---

## 二、 32GB 最低配置下的 cgroups v2 保底参数（核心！）

现代 Linux（Ubuntu 24.04 / AlmaLinux 9）默认开启 **cgroups v2**，每个用户的 `tmux`、`claude` 以及 `mutagen-agent` 进程都会自动落入各自独立的 `user-<UID>.slice` 中。只要应用 [configs/workstation/systemd-cgroups-isolation.conf](../configs/workstation/systemd-cgroups-isolation.conf)（或运行 `scripts/setup-workstation.sh` 自动写入），即可实现极低成本的硬保护：

| 资源项 | 远程用户默认限制 (`user-.slice.d/`) | 驻场用户高优先级 (`user-<ONSITE_UID>.slice.d/`) | 保护效果 |
| :--- | :--- | :--- | :--- |
| **CPU 权重 (`CPUWeight`)** | `50`（低权重） | `300`（高权重） | 平时远程可跑满核；驻场一动桌面/浏览器，内核立刻优先响应驻场 |
| **单用户 CPU 封顶 (`CPUQuota`)** | `400%`（以 6~8 核为例限制最多 4 核） | 不限制 | 防止单个远程测试脚本把 6~8 核吃干导致桌面掉帧 |
| **内存软/硬上限 (`MemoryHigh`/`MemoryMax`)** | `4G` / **`6G`**（16GB 底线机器建议降为 `2.5G` / **`4G`**） | `20G` / **`24G`** | **最关键保底**：单个 `claude` 子进程即使内存泄漏，OOM 只会在该远程用户的 slice 内触发，绝不会卡死或杀掉驻场 GNOME 桌面 |
| **磁盘 I/O 权重 (`IOWeight`)** | `50` | `300` | 避免 Mutagen 首次全量扫盘卡住驻场打开本地文件 |
| **最大进程数 (`TasksMax`)** | `1024` | `4096` | 防止失控脚本拉起无限子进程 |

---

## 三、 Mutagen 场景必改的 `inotify` 内核扩容

5–6 个人同时在工作站开启 Mutagen 文件监听，很容易撞上 Linux 默认偏小的 `fs.inotify.max_user_watches` 上限（通常只有 8192~65536），一旦耗尽就会连带导致**驻场人员的桌面 VS Code 弹出监听失效报错**。

只需写入 [configs/workstation/99-cern-workstation-inotify.conf](../configs/workstation/99-cern-workstation-inotify.conf)：
- `fs.inotify.max_user_watches = 524288`
- `fs.inotify.max_user_instances = 1024`

对 32GB/16GB 内存来说，这点内核监听结构几乎不占内存，却能一劳永逸解决 5–6 人并发同步冲突。

---

## 四、 电源安全与主动简化项

1. **禁止休眠 + 保留自动锁屏（必做）**：
   - `sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target`，确保机器 24 小时待命不掉线；
   - 在 GNOME 设置里开启 5~10 分钟空闲息屏自动锁屏，满足 CERN OC5 物理防未授权访问要求。
2. **SSH 基础边界加固**：
   - 禁止 `root` 登录、禁用 `-R` 反向端口转发（`AllowTcpForwarding local`、`GatewayPorts no`），同时完整支持 `tmux` 与 Mutagen 传输；5–6 人小团队初期可暂不强制关闭普通密码登录，待全员把公钥配置妥当后再关闭。
3. **不做的重运维**：
   - **不上 XFS/ext4 硬磁盘配额**：5–6 人靠 `mutagen.yml` 过滤大文件，驻场管理员偶尔执行一次 `sudo du -sh /home/*` 查看容量即可。
