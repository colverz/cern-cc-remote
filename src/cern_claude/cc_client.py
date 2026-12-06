"""远端官方原版 Claude Code (cc) TUI 无缝启动与登录管理模块。"""

from __future__ import annotations

import shlex
import shutil
import subprocess
from typing import Sequence

from cern_claude import ui
from cern_claude.config import sanitize_session_name
from cern_claude.mutagen_mgr import quote_remote_path


def build_open_tmux_command(
    remote_dir: str,
    session_name: str,
    continue_last: bool = False,
    extra_claude_args: Sequence[str] = (),
) -> str:
    """
    构建在远端持久化 tmux 会话中启动官方原版 `claude` TUI 的 shell 命令：
      - 若 tmux 会话已存在：直接 `tmux attach` 接管现场（保留已有上下文与权限状态）
      - 若首次启动：进入同步项目目录，把 ~/.local/bin 加入 PATH，拉起官方原版 `claude`，
        并在退出后保留交互 shell（避免意外报错一闪而过）。
    """
    q_session = shlex.quote(session_name)
    q_dir = quote_remote_path(remote_dir)

    claude_parts = ["claude"]
    if continue_last:
        claude_parts.append("--continue")
    claude_parts.extend(shlex.quote(a) for a in extra_claude_args)
    claude_cmd = " ".join(claude_parts)

    inner_cmd = f'export PATH="$HOME/.local/bin:$PATH"; {claude_cmd}; exec ${{SHELL:-bash}}'
    return (
        f"if tmux has-session -t {q_session} 2>/dev/null; then "
        f"exec tmux attach -t {q_session}; "
        f"else "
        f"cd {q_dir} && exec tmux new-session -s {q_session} {shlex.quote(inner_cmd)}; "
        f"fi"
    )


def open_native_cc(
    host: str,
    remote_dir: str,
    project_name: str,
    continue_last: bool = False,
    extra_claude_args: Sequence[str] = (),
) -> int:
    if not shutil.which("ssh"):
        ui.fail("未找到 ssh 命令。")
        return 1

    session_name = f"claude-{sanitize_session_name(project_name)}"
    remote_cmd = build_open_tmux_command(
        remote_dir=remote_dir,
        session_name=session_name,
        continue_last=continue_last,
        extra_claude_args=extra_claude_args,
    )
    ui.step("CC", f"正在进入 {host} 的持久化 tmux ({session_name}) 并启动官方原生 Claude TUI...")
    res = subprocess.run(["ssh", "-t", host, remote_cmd])
    return res.returncode


def login_remote_cc(host: str) -> int:
    if not shutil.which("ssh"):
        ui.fail("未找到 ssh 命令。")
        return 1

    ui.banner("cern-claude login", f"在远端 {host} 登录个人 Claude 账号")
    ui.info("提示: 登录后请确认已在 Claude 网页端 Settings -> Privacy 中关闭模型训练开关。")
    remote_cmd = 'export PATH="$HOME/.local/bin:$PATH"; claude auth login'
    res = subprocess.run(["ssh", "-t", host, remote_cmd])
    return res.returncode
