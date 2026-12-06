"""统一远端 SSH / SCP 传输与工作站探测层。"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from cern_claude import ui
from cern_claude.config import sanitize_session_name
from cern_claude.mutagen_mgr import quote_remote_path


def build_open_tmux_command(
    remote_dir: str,
    project_name: str,
    launch_claude: bool = True,
    continue_last: bool = False,
    extra_claude_args: Sequence[str] = (),
) -> str:
    """构造远端 tmux 会话命令：目录可不存在则自动创建，会话已存在直接 attach，否则新建。"""
    session = f"claude-{sanitize_session_name(project_name)}"
    q_sess = shlex.quote(session)
    q_dir = quote_remote_path(remote_dir)

    if not launch_claude:
        return (
            f"mkdir -p {q_dir} && cd {q_dir} && "
            f"tmux new -As {q_sess}"
        )

    cc_parts: List[str] = ["claude"]
    if continue_last:
        cc_parts.append("--continue")
    for tok in extra_claude_args:
        cc_parts.append(shlex.quote(tok))
    cc_cmd = " ".join(cc_parts)

    inner_cmd = (
        f"export PATH=\"$HOME/.local/bin:$PATH\"; "
        f"exec bash -lc {shlex.quote(cc_cmd + '; exec bash')}"
    )
    return (
        f"mkdir -p {q_dir} && cd {q_dir} && "
        f"if tmux has-session -t {q_sess} 2>/dev/null; then "
        f"exec tmux attach -t {q_sess}; "
        f"else exec tmux new-session -s {q_sess} {shlex.quote(inner_cmd)}; fi"
    )


def render_ssh_config_snippet(mode: str = "cern") -> str:
    """生成可直接追加到 ~/.ssh/config 的标准主机配置模板。"""
    if mode == "test":
        return (
            "# cern-claude 通用测试服务器 SSH 配置模板 (请替换 <SERVER_IP> 与 <USER>)\n"
            "Host test-ws\n"
            "    HostName <SERVER_IP>\n"
            "    User <USER>\n"
            "    IdentityFile ~/.ssh/id_ed25519\n"
            "    IdentitiesOnly yes\n"
            "    ServerAliveInterval 30\n"
            "    ServerAliveCountMax 4\n"
        )
    return (
        "# cern-claude CERN 双跳 Bastion + 科研工作站 SSH 配置模板 (请替换 <CERN_USER> 与 <WORKSTATION_HOST>)\n"
        "Host cern-bastion\n"
        "    HostName lxtunnel.cern.ch\n"
        "    User <CERN_USER>\n"
        "    GSSAPIAuthentication yes\n"
        "    ServerAliveInterval 30\n"
        "\n"
        "Host cern-ws\n"
        "    HostName <WORKSTATION_HOST>\n"
        "    User <CERN_USER>\n"
        "    ProxyJump cern-bastion\n"
        "    ServerAliveInterval 30\n"
        "    ServerAliveCountMax 4\n"
        "    # Linux / macOS / WSL2 可取消下方三行注释启用 ControlMaster 秒开:\n"
        "    # ControlMaster auto\n"
        "    # ControlPath ~/.ssh/cm-%r@%h:%p\n"
        "    # ControlPersist 4h\n"
    )


class RemoteHost:
    """封装与远端工作站之间的 SSH / SCP / 探针 / TUI 操作。"""

    def __init__(self, host: str) -> None:
        self.host = host

    @staticmethod
    def ensure_local_ssh_tools() -> bool:
        for tool in ("ssh", "scp"):
            if not shutil.which(tool):
                ui.fail(f"本地缺少 `{tool}` 命令，请先安装 OpenSSH Client。")
                return False
        return True

    def run(
        self,
        remote_cmd: str,
        capture: bool = False,
        interactive: bool = False,
        timeout: Optional[float] = None,
        connect_timeout: Optional[int] = None,
    ) -> subprocess.CompletedProcess:
        cmd: List[str] = ["ssh"]
        if interactive:
            cmd.append("-t")
        if connect_timeout is not None:
            cmd.extend(["-o", f"ConnectTimeout={connect_timeout}"])
        cmd.extend([self.host, remote_cmd])
        return subprocess.run(
            cmd,
            capture_output=capture,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )

    def scp_upload(self, local_path: Path, remote_path: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["scp", str(local_path), f"{self.host}:{remote_path}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def ensure_master(self) -> bool:
        if os.name == "nt":
            ui.info(f"原生 Windows OpenSSH 跳过 ControlMaster，使用公钥直连 ({self.host})")
            return True
        if not shutil.which("ssh"):
            ui.warn("未找到 ssh 命令，跳过主控隧道建立。")
            return False

        check = subprocess.run(
            ["ssh", "-O", "check", self.host],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if check.returncode == 0:
            ui.ok(f"SSH 主控隧道已就绪 ({self.host})")
            return True

        ui.step("SSH", f"正在建立主控复用隧道: ssh -MNf {self.host}")
        res = subprocess.run(["ssh", "-MNf", self.host])
        if res.returncode == 0:
            ui.ok(f"SSH 主控隧道已建立 ({self.host})")
            return True
        ui.warn(
            f"SSH ControlMaster 启动失败（若在原生 Windows 环境下属正常现象，请确认 ~/.ssh/config 已配置 Host {self.host}）。"
        )
        return False

    def close_master(self) -> bool:
        if os.name == "nt":
            ui.info(f"原生 Windows OpenSSH 无 ControlMaster 进程需关闭 ({self.host})")
            return True
        if not shutil.which("ssh"):
            return False
        res = subprocess.run(
            ["ssh", "-O", "exit", self.host],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if res.returncode == 0:
            ui.ok(f"已关闭 SSH ControlMaster ({self.host})")
            return True
        ui.info(f"SSH ControlMaster 未运行 ({self.host})")
        return False

    def ensure_dir(self, remote_dir: str) -> bool:
        res = self.run(f"mkdir -p {quote_remote_path(remote_dir)}", capture=True, connect_timeout=8)
        return res.returncode == 0

    def probe(self, remote_dir: str, project_name: Optional[str] = None) -> Dict[str, Any]:
        """单次 SSH 往返探测远端主机、关键二进制、pc-run 版本、目录与 tmux 状态。"""
        result: Dict[str, Any] = {
            "reachable": False,
            "error": "",
            "hostname": "",
            "binaries": {},
            "pc_run_version": "",
            "sync_dir_exists": False,
            "tmux_active": None,
        }
        if not shutil.which("ssh"):
            result["error"] = "本地缺少 ssh 命令"
            return result

        remote_dir_expr = quote_remote_path(remote_dir)
        tmux_probe = ""
        if project_name:
            sess = f"claude-{sanitize_session_name(project_name)}"
            tmux_probe = (
                f"if tmux has-session -t {shlex.quote(sess)} 2>/dev/null; then "
                f"echo 'TMUX_SESSION:ACTIVE'; else echo 'TMUX_SESSION:INACTIVE'; fi; "
            )

        script = (
            "export PATH=\"$HOME/.local/bin:$PATH\"; "
            "echo \"HOST:$(hostname)\"; "
            "for b in python3 tmux claude pc-run; do "
            "if command -v $b >/dev/null 2>&1; then echo \"BIN:$b:OK:$(command -v $b)\"; "
            "else echo \"BIN:$b:MISSING:-\"; fi; done; "
            "if command -v pc-run >/dev/null 2>&1; then "
            "ver=$(pc-run --version 2>/dev/null | head -n1 || true); "
            "echo \"PCRUN_VER:${ver:-unknown}\"; "
            "fi; "
            f"if [ -d {remote_dir_expr} ]; then echo 'DIR:OK'; else echo 'DIR:MISSING'; fi; "
            f"{tmux_probe}"
        )
        proc = self.run(script, capture=True, connect_timeout=8)
        if proc.returncode != 0:
            result["error"] = proc.stderr.strip() or f"SSH exit {proc.returncode}"
            return result

        result["reachable"] = True
        for line in proc.stdout.splitlines():
            if line.startswith("HOST:"):
                result["hostname"] = line.split(":", 1)[1].strip()
            elif line.startswith("BIN:"):
                _, name, status, path = (line.split(":", 3) + ["", "", ""])[:4]
                result["binaries"][name] = (status == "OK", path)
            elif line.startswith("PCRUN_VER:"):
                result["pc_run_version"] = line.split(":", 1)[1].strip()
            elif line == "DIR:OK":
                result["sync_dir_exists"] = True
            elif line == "DIR:MISSING":
                result["sync_dir_exists"] = False
            elif line == "TMUX_SESSION:ACTIVE":
                result["tmux_active"] = True
            elif line == "TMUX_SESSION:INACTIVE":
                result["tmux_active"] = False
        return result

    def deploy_pc_run(
        self,
        remote_cli_src: Path,
        register_mcp: bool = False,
        expected_version: Optional[str] = None,
    ) -> Tuple[bool, Dict[str, Any]]:
        """免 sudo 部署 pc-run 到 ~/.local/bin/pc-run，并可选注册 Claude MCP Server。"""
        info: Dict[str, Any] = {
            "binaries": {},
            "mcp_status": "skipped",
            "pc_run_version": "",
        }
        if not self.ensure_local_ssh_tools():
            return False, info
        if not remote_cli_src.is_file():
            ui.fail(f"缺少源文件: {remote_cli_src}")
            return False, info

        r_mkdir = self.run("mkdir -p ~/.local/bin ~/.cache/cern-claude && chmod 700 ~/.cache/cern-claude", capture=True, connect_timeout=8)
        if r_mkdir.returncode != 0:
            ui.fail(f"无法通过 SSH 连接 {self.host}: {r_mkdir.stderr.strip()}")
            return False, info

        r_scp = self.scp_upload(remote_cli_src, "~/.local/bin/pc-run")
        if r_scp.returncode != 0:
            ui.fail(f"scp 上传失败: {r_scp.stderr.strip()}")
            return False, info

        remote_post = (
            "sed -i 's/\\r$//' ~/.local/bin/pc-run && "
            "chmod 755 ~/.local/bin/pc-run && "
            "if ! grep -qs 'cern-claude PATH' ~/.bashrc 2>/dev/null; then "
            "printf '\\n# cern-claude PATH\\nexport PATH=\"$HOME/.local/bin:$PATH\"\\n' >> ~/.bashrc; "
            "fi && "
            "~/.local/bin/pc-run --version 2>/dev/null || echo 'pc-run installed'"
        )
        r_post = self.run(remote_post, capture=True)
        if r_post.returncode != 0:
            ui.warn("远端后处理脚本返回非零状态，请手动检查 ~/.local/bin/pc-run。")
        else:
            ver_line = r_post.stdout.strip().splitlines()[-1] if r_post.stdout.strip() else ""
            info["pc_run_version"] = ver_line
            ui.ok(f"已安装远端可执行命令 ~/.local/bin/pc-run ({ver_line})")
            if expected_version and expected_version not in ver_line:
                ui.warn(f"远端版本 ({ver_line}) 与期望 ({expected_version}) 不完全一致。")

        probe = self.run(
            "export PATH=\"$HOME/.local/bin:$PATH\"; "
            "for b in python3 tmux claude; do "
            "if command -v $b >/dev/null 2>&1; then echo \"$b:OK\"; else echo \"$b:MISSING\"; fi; done",
            capture=True,
        )
        for line in probe.stdout.splitlines():
            if ":" in line:
                bname, bst = line.split(":", 1)
                info["binaries"][bname] = (bst == "OK")

        if register_mcp:
            reg_cmd = (
                "export PATH=\"$HOME/.local/bin:$PATH\"; "
                "if command -v claude >/dev/null 2>&1; then "
                "claude mcp remove pc-run -s user >/dev/null 2>&1 || true; "
                "claude mcp add -s user pc-run -- \"$HOME/.local/bin/pc-run\" --mcp; "
                "else echo 'CLAUDE_NOT_INSTALLED'; fi"
            )
            reg = self.run(reg_cmd, capture=True)
            if "CLAUDE_NOT_INSTALLED" in reg.stdout:
                info["mcp_status"] = "claude_missing"
                ui.warn("远端尚未安装 `claude` CLI，安装后可再次运行 `cern-claude deploy --register-mcp`。")
            elif reg.returncode == 0:
                info["mcp_status"] = "registered"
                ui.ok("已注册 Claude Code 原生 MCP 工具: `ping_pc` 与 `run_on_pc`")
            else:
                info["mcp_status"] = "failed"
                ui.warn(f"自动注册 MCP 未完成（CLI `pc-run` 仍可直接用）: {reg.stderr.strip()}")

        return True, info

    def open_tmux(
        self,
        remote_dir: str,
        project_name: str,
        launch_claude: bool = True,
        continue_last: bool = False,
        extra_claude_args: Sequence[str] = (),
    ) -> int:
        if not shutil.which("ssh"):
            ui.fail("未找到 ssh 命令。")
            return 1
        session = f"claude-{sanitize_session_name(project_name)}"
        remote_cmd = build_open_tmux_command(
            remote_dir=remote_dir,
            project_name=project_name,
            launch_claude=launch_claude,
            continue_last=continue_last,
            extra_claude_args=extra_claude_args,
        )
        label = "原生 Claude TUI" if launch_claude else "交互式终端"
        ui.step("TUI", f"连接 {self.host} 的持久化 tmux 会话 `{session}` ({label}) ...")
        ui.info("提示: 在远端目录输入 `claude` 即可原生运行；离开时按 `Ctrl+B` 再按 `D` 挂起会话不断流。")
        return self.run(remote_cmd, interactive=True).returncode

    def login_claude(self) -> int:
        if not shutil.which("ssh"):
            ui.fail("未找到 ssh 命令。")
            return 1
        ui.banner("cern-claude login", f"在 {self.host} 上直接以原生官方 CLI 登录个人 Claude 账号")
        ui.info("登录全程仅在远端工作站进行，凭据安全保存在远端用户私有 ~/.claude 目录（权限 700）。")
        return self.run(
            'export PATH="$HOME/.local/bin:$PATH"; claude auth login || claude login',
            interactive=True,
        ).returncode
