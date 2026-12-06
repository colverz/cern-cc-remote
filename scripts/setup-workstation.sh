#!/usr/bin/env bash
# ==============================================================================
# CERN 5–6 人课题组 Linux 工作站轻量初始化脚本 (v4)
# 适用系统: Ubuntu 24.04 LTS Desktop (apt) / AlmaLinux 9 Workstation (dnf)
#
# 功能（仅做高收益保底，不搞过度运维、不盲目关闭密码登录防锁门）：
#   1. 安装基础依赖 (openssh-server, tmux, curl, git) 并启用 sshd
#   2. 创建 cern-onsite 与 cern-remote 用户组
#   3. 屏蔽系统自动休眠 (保证 24 小时远程可用，桌面锁屏请在 GUI 设置开启)
#   4. 扩容 Linux inotify 句柄 (防 5–6 人 Mutagen 并发触发桌面报错)
#   5. 配置轻量 systemd cgroups v2 (32GB 标准配额；支持 --low-mem 适配 16GB 底线)
#   6. 写入基础 SSH 安全边界 (/etc/ssh/sshd_config.d/99-cern-workstation.conf)
#
# 用法示例：
#   sudo ./setup-workstation.sh --onsite-user zhangsan
#   sudo ./setup-workstation.sh --onsite-user zhangsan --low-mem
# ==============================================================================

set -euo pipefail

ONSITE_USER=""
LOW_MEM="false"

usage() {
  cat <<'EOF'
用法: sudo ./setup-workstation.sh [--onsite-user <username>] [--low-mem]

选项:
  --onsite-user <username>  指定驻 CERN 本地主力用户的 Linux 用户名，为其赋予高优先级 cgroups 保护
  --low-mem                 若工作站为 16GB 内存底线配置，使用更保守的 4G 单人硬限 (默认为 32GB 标准的 6G)
  -h, --help                显示本帮助信息
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --onsite-user)
      [[ $# -ge 2 ]] || { echo "错误: --onsite-user 需要提供用户名参数" >&2; exit 1; }
      ONSITE_USER="$2"
      shift 2
      ;;
    --low-mem)
      LOW_MEM="true"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "错误: 未知参数 $1" >&2
      usage
      exit 1
      ;;
  esac
done

if [[ "${EUID}" -ne 0 ]]; then
  echo "错误: 请使用 sudo 或 root 权限运行本脚本。" >&2
  exit 1
fi

echo "==> [1/6] 检测操作系统并安装基础软件包 (openssh-server, tmux, curl, git)..."
if command -v apt-get >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get install -y openssh-server tmux curl git
  SSH_SERVICE="ssh"
elif command -v dnf >/dev/null 2>&1; then
  dnf install -y openssh-server tmux curl git
  SSH_SERVICE="sshd"
else
  echo "错误: 仅支持 Ubuntu/Debian (apt) 或 AlmaLinux/RHEL (dnf)。" >&2
  exit 1
fi

systemctl enable --now "${SSH_SERVICE}"

echo "==> [2/6] 创建 cern-onsite 与 cern-remote 用户组..."
groupadd -f cern-onsite
groupadd -f cern-remote

echo "==> [3/6] 屏蔽系统自动休眠与挂起（保持 24h 可用；请在桌面设置开启空闲锁屏）..."
systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target

echo "==> [4/6] 扩容 inotify 内核句柄（适配 5–6 人 Mutagen 双向同步）..."
cat > /etc/sysctl.d/99-cern-workstation-inotify.conf <<'EOF'
fs.inotify.max_user_watches = 524288
fs.inotify.max_user_instances = 1024
fs.inotify.max_user_queued_events = 16384
EOF
sysctl --system >/dev/null

echo "==> [5/6] 配置轻量 systemd cgroups v2 资源保底..."
mkdir -p /etc/systemd/system/user-.slice.d

if [[ "${LOW_MEM}" == "true" ]]; then
  REMOTE_HIGH="2500M"
  REMOTE_MAX="4G"
  REMOTE_SWAP_MAX="256M"
  ONSITE_HIGH="10G"
  ONSITE_MAX="12G"
else
  REMOTE_HIGH="4G"
  REMOTE_MAX="6G"
  REMOTE_SWAP_MAX="512M"
  ONSITE_HIGH="20G"
  ONSITE_MAX="24G"
fi

cat > /etc/systemd/system/user-.slice.d/50-remote-default-limits.conf <<EOF
[Slice]
CPUWeight=50
CPUQuota=400%
MemoryHigh=${REMOTE_HIGH}
MemoryMax=${REMOTE_MAX}
MemorySwapMax=${REMOTE_SWAP_MAX}
IOWeight=50
TasksMax=1024
EOF

if [[ -n "${ONSITE_USER}" ]]; then
  if id "${ONSITE_USER}" >/dev/null 2>&1; then
    ONSITE_UID="$(id -u "${ONSITE_USER}")"
    usermod -aG cern-onsite "${ONSITE_USER}"
    mkdir -p "/etc/systemd/system/user-${ONSITE_UID}.slice.d"
    cat > "/etc/systemd/system/user-${ONSITE_UID}.slice.d/60-onsite-priority.conf" <<EOF
[Slice]
CPUWeight=300
CPUQuota=
MemoryHigh=${ONSITE_HIGH}
MemoryMax=${ONSITE_MAX}
IOWeight=300
TasksMax=4096
EOF
    echo "    已为驻场用户 ${ONSITE_USER} (UID ${ONSITE_UID}) 配置高优先级保障。"
  else
    echo "警告: 用户 ${ONSITE_USER} 尚未创建，跳过个人高优先级配置。建好用户后可重新运行本脚本。" >&2
  fi
fi

systemctl daemon-reload

echo "==> [6/6] 应用基础 SSH 边界加固（禁止 root 登录与 -R 反向代理，保留密码登录防锁门）..."
mkdir -p /etc/ssh/sshd_config.d
cat > /etc/ssh/sshd_config.d/99-cern-workstation.conf <<'EOF'
PermitRootLogin no
AllowTcpForwarding local
GatewayPorts no
PermitTunnel no
X11Forwarding no
PubkeyAuthentication yes
GSSAPIAuthentication yes
GSSAPICleanupCredentials yes
ClientAliveInterval 60
ClientAliveCountMax 5
EOF

if sshd -t; then
  systemctl reload "${SSH_SERVICE}"
  echo "    sshd 配置校验通过并已重载。"
else
  echo "错误: sshd -t 校验失败，请检查 /etc/ssh/sshd_config.d/99-cern-workstation.conf！" >&2
  exit 1
fi

cat <<'EOF'

==============================================================================
初始化完成！接下来只需手动做 3 步：
  1. 为每位成员按 CERN 同名建立账户（并设 0700）：
     sudo adduser <cern_user> && sudo usermod -aG cern-remote <cern_user> && sudo chmod 700 /home/<cern_user>
  2. 安装 Node.js (v20+) 与官方 Claude Code CLI：
     npm install -g @anthropic-ai/claude-code
  3. 确认 GNOME 桌面“设置 -> 隐私 -> 屏幕锁定”已开启 5~10 分钟自动锁屏，
     并在 CERN LanDB 登记本机与负责人信息。
==============================================================================
EOF
