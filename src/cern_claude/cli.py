"""cern-claude 统一本地 CLI 入口。"""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from cern_claude import __version__, ui
from cern_claude.cc_client import login_remote_cc, open_native_cc
from cern_claude.config import (
    CONFIG_FILENAME,
    default_remote_dir,
    load_project_config,
    sanitize_session_name,
    scaffold_project,
    switch_host,
)
from cern_claude.mutagen_mgr import (
    DEFAULT_MUTAGEN_VERSION,
    MANAGED_BIN_DIR,
    ensure_mutagen_sync,
    find_mutagen,
    get_mutagen_project_status,
    install_mutagen,
    quote_remote_path,
    stop_mutagen_sync,
)
from cern_claude.protocol import find_project_root, queue_paths
from cern_claude.runner import run_daemon


def _run(cmd: List[str], capture: bool = False, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=capture,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def _resolve_host_and_dir(
    root: Path,
    cli_host: Optional[str],
    cli_remote_dir: Optional[str],
) -> Tuple[str, str, str]:
    cfg = load_project_config(root)
    project_name = str(cfg.get("project_name") or root.name or "research")
    host = cli_host or str(cfg.get("host") or "test-ws")
    remote_dir = cli_remote_dir or str(cfg.get("remote_dir") or default_remote_dir(project_name))
    return project_name, host, remote_dir


def _ensure_ssh_master(host: str) -> bool:
    if os.name == "nt":
        ui.info(f"原生 Windows OpenSSH 跳过 ControlMaster，使用公钥直连 ({host})")
        return True

    if not shutil.which("ssh"):
        ui.warn("未找到 ssh 命令，跳过主控隧道建立。")
        return False

    check = _run(["ssh", "-O", "check", host], capture=True)
    if check.returncode == 0:
        ui.ok(f"SSH 主控隧道已就绪 ({host})")
        return True

    ui.step("SSH", f"正在建立主控复用隧道: ssh -MNf {host}")
    res = _run(["ssh", "-MNf", host])
    if res.returncode == 0:
        ui.ok(f"SSH 主控隧道已建立 ({host})")
        return True

    ui.warn(
        f"SSH ControlMaster 启动失败（若在原生 Windows 环境下属正常现象，请使用 WSL2 或确认 ~/.ssh/config 中已配置 Host {host}）。"
    )
    return False


def _require_mutagen_bin() -> Optional[str]:
    mbin, source = find_mutagen()
    if mbin:
        label = "内置托管" if source == "managed" else "系统 PATH"
        ui.ok(f"Mutagen ({label}): {mbin}")
        return mbin
    ui.fail("未找到 Mutagen。请先运行 `cern-claude install-mutagen` 一键自动安装。")
    return None


def _run_with_background_runner(
    root: Path,
    poll: float,
    extra_allow: List[str],
    allow_all: bool,
    explicit_python: Optional[str],
    max_timeout: float,
    foreground_fn: Callable[[], int],
) -> int:
    queue_paths(root)
    log_path = root / ".claude-run" / "runner.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        "-m",
        "cern_claude",
        "runner",
        "--root",
        str(root),
        "--poll",
        str(poll),
        "--timeout",
        str(max_timeout),
    ]
    for item in extra_allow:
        if item.strip():
            cmd.extend(["--allow", item.strip()])
    if allow_all:
        cmd.append("--allow-all")
    if explicit_python:
        cmd.extend(["--python", explicit_python])

    src_root = str(Path(__file__).resolve().parents[1])
    child_env = dict(os.environ)
    existing_pp = child_env.get("PYTHONPATH", "")
    child_env["PYTHONPATH"] = f"{src_root}{os.pathsep}{existing_pp}" if existing_pp else src_root
    child_env["PYTHONUNBUFFERED"] = "1"
    child_env["NO_COLOR"] = "1"

    with open(log_path, "w", encoding="utf-8") as lf:
        proc = subprocess.Popen(
            cmd,
            stdout=lf,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=child_env,
        )
        time.sleep(0.2)
        ui.info(f"后台 local-runner 子进程已启动 (PID={proc.pid}, 日志: {log_path})")
        try:
            return foreground_fn()
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
            ui.info("后台 local-runner 已随会话退出停止。")


def cmd_install_mutagen(args: argparse.Namespace) -> int:
    ui.banner("cern-claude install-mutagen", f"托管安装目录 -> {MANAGED_BIN_DIR}")
    try:
        install_mutagen(
            version=args.version,
            proxy=args.proxy,
            mirror=args.mirror,
            from_archive=Path(args.from_archive) if args.from_archive else None,
        )
        return 0
    except Exception as exc:
        ui.fail(f"Mutagen 安装失败: {exc}")
        return 1


def cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    ui.banner("cern-claude init", f"初始化项目协同脚手架 -> {root}")
    res = scaffold_project(
        root=root,
        host=args.host,
        remote_dir=args.remote_dir,
        force=args.force,
    )
    cfg = res["config"]
    ui.ok(f"已写入配置: {res['config_path'].name} (host={cfg['host']}, remote_dir={cfg['remote_dir']})")
    if res["mutagen_written"]:
        ui.ok(f"已生成: {res['mutagen_path'].name}")
    else:
        ui.info(f"保留既有 {res['mutagen_path'].name}（如需覆盖请加 --force）")
    ui.ok(f"已更新协作指令: {res['claude_path'].name}")
    ui.ok(f"已确保忽略规则: {res['gitignore_path'].name}")
    print()
    ui.info("下一步：")
    print(f"  1. 安装托管 Mutagen (若未安装): cern-claude install-mutagen")
    print(f"  2. 部署远端单文件 pc-run:        cern-claude deploy --host {cfg['host']} --register-mcp")
    print(f"  3. 首次登录远端个人 Claude:      cern-claude login --host {cfg['host']}")
    print("  4. 一键进入远端原生 Claude TUI:  cern-claude open")
    return 0


def cmd_deploy(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    _, host, _ = _resolve_host_and_dir(root, args.host, None)

    for tool in ("ssh", "scp"):
        if not shutil.which(tool):
            ui.fail(f"本地缺少 `{tool}` 命令，无法自动部署。")
            return 1

    remote_cli_src = Path(__file__).resolve().parent / "remote_cli.py"
    if not remote_cli_src.is_file():
        ui.fail(f"缺少源文件: {remote_cli_src}")
        return 1

    ui.banner("cern-claude deploy", f"免 sudo 部署 pc-run (CLI + MCP) 至 {host}:~/.local/bin/pc-run")

    ui.step("1/4", f"检查并创建远端目录 {host}:~/.local/bin ...")
    r_mkdir = _run(["ssh", host, "mkdir -p ~/.local/bin"])
    if r_mkdir.returncode != 0:
        ui.fail("无法通过 SSH 连接目标主机，请先检查 ~/.ssh/config。")
        return r_mkdir.returncode

    ui.step("2/4", "上传独立单文件 remote_cli.py -> ~/.local/bin/pc-run ...")
    r_scp = _run(["scp", str(remote_cli_src), f"{host}:~/.local/bin/pc-run"])
    if r_scp.returncode != 0:
        ui.fail("scp 上传失败。")
        return r_scp.returncode

    remote_post = (
        "sed -i 's/\\r$//' ~/.local/bin/pc-run && "
        "chmod 755 ~/.local/bin/pc-run && "
        "if ! grep -qs 'cern-claude PATH' ~/.bashrc 2>/dev/null; then "
        "printf '\\n# cern-claude PATH\\nexport PATH=\"$HOME/.local/bin:$PATH\"\\n' >> ~/.bashrc; "
        "fi && "
        "~/.local/bin/pc-run --help >/dev/null 2>&1 || true"
    )
    r_post = _run(["ssh", host, remote_post])
    if r_post.returncode != 0:
        ui.warn("远端后处理脚本返回非零状态，请手动检查 ~/.local/bin/pc-run。")
    else:
        ui.ok("已安装远端可执行命令 ~/.local/bin/pc-run")

    ui.step("3/4", "检查远端软件栈 (python3 / tmux / claude) ...")
    probe_cmd = (
        "for b in python3 tmux claude; do "
        "if command -v $b >/dev/null 2>&1; then echo \"$b:OK\"; else echo \"$b:MISSING\"; fi; "
        "done"
    )
    probe = _run(["ssh", host, probe_cmd], capture=True)
    for line in probe.stdout.splitlines():
        if line.endswith(":OK"):
            ui.ok(f"远端 {line.split(':', 1)[0]} 已就绪")
        elif line.endswith(":MISSING"):
            tool_name = line.split(":", 1)[0]
            ui.warn(f"远端缺少 `{tool_name}`，请按 QUICKSTART.md 安装。")

    if args.register_mcp:
        ui.step("4/4", "为远端 Claude Code 注册 stdio MCP Server (`pc-run --mcp`) ...")
        reg_cmd = (
            "if command -v claude >/dev/null 2>&1; then "
            "claude mcp remove pc-run -s user >/dev/null 2>&1 || true; "
            "claude mcp add -s user pc-run -- \"$HOME/.local/bin/pc-run\" --mcp; "
            "else echo 'CLAUDE_NOT_INSTALLED'; fi"
        )
        reg = _run(["ssh", host, reg_cmd], capture=True)
        if "CLAUDE_NOT_INSTALLED" in reg.stdout:
            ui.warn("远端尚未安装 `claude` CLI，安装后可再次运行 `cern-claude deploy --register-mcp`。")
        elif reg.returncode == 0:
            ui.ok("已注册 Claude Code 原生 MCP 工具: `ping_pc` 与 `run_on_pc`")
        else:
            ui.warn(f"自动注册 MCP 未完成（可忽略，CLI `pc-run` 仍可直接用）: {reg.stderr.strip()}")
    else:
        ui.step("4/4", "跳过 MCP 注册（需要时可加 `--register-mcp`）")

    print()
    ui.ok(f"部署完成！运行 `cern-claude doctor --host {host}` 可做全链路自检。")
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    _, host, _ = _resolve_host_and_dir(root, args.host, None)
    return login_remote_cc(host)


def cmd_open(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    cfg = load_project_config(root)
    project_name, host, remote_dir = _resolve_host_and_dir(root, args.host, args.remote_dir)

    extra_allow = list(cfg.get("allow", [])) + list(args.allow or [])

    ui.banner("cern-claude open", f"项目={project_name} | 一键整合 Mutagen + Runner + 原生 Claude TUI ({host})")

    if not args.no_ssh_master:
        _ensure_ssh_master(host)

    if not args.no_mutagen:
        mbin = _require_mutagen_bin()
        if not mbin or not ensure_mutagen_sync(mbin, root, host, remote_dir):
            return 1

    extra_claude = list(args.claude_args or [])
    if extra_claude and extra_claude[0] == "--":
        extra_claude = extra_claude[1:]

    def _launch_cc() -> int:
        return open_native_cc(
            host=host,
            remote_dir=remote_dir,
            project_name=project_name,
            continue_last=args.continue_last,
            extra_claude_args=extra_claude,
        )

    if args.no_runner:
        return _launch_cc()

    return _run_with_background_runner(
        root=root,
        poll=args.poll,
        extra_allow=extra_allow,
        allow_all=args.allow_all,
        explicit_python=args.python,
        max_timeout=args.timeout,
        foreground_fn=_launch_cc,
    )


def cmd_up(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    cfg = load_project_config(root)
    project_name, host, remote_dir = _resolve_host_and_dir(root, args.host, args.remote_dir)

    extra_allow = list(cfg.get("allow", [])) + list(args.allow or [])
    confirm = bool(args.confirm or cfg.get("confirm", False))

    ui.banner("cern-claude up", f"项目={project_name} | 远端={host}:{remote_dir}")

    if not args.no_ssh_master:
        _ensure_ssh_master(host)
    if not args.no_mutagen:
        mbin = _require_mutagen_bin()
        if not mbin or not ensure_mutagen_sync(mbin, root, host, remote_dir):
            return 1

    if not args.attach:
        print()
        return run_daemon(
            root=root,
            poll=args.poll,
            extra_allow=extra_allow,
            allow_all=args.allow_all,
            explicit_python=args.python,
            confirm=confirm,
            max_timeout=args.timeout,
        )

    if confirm:
        ui.warn("--attach 模式下后台 Runner 不便阻塞输入确认，建议单独终端运行 `cern-claude up --confirm`。")

    return _run_with_background_runner(
        root=root,
        poll=args.poll,
        extra_allow=extra_allow,
        allow_all=args.allow_all,
        explicit_python=args.python,
        max_timeout=args.timeout,
        foreground_fn=lambda: _attach_tmux(host, remote_dir, project_name),
    )


def _attach_tmux(host: str, remote_dir: str, project_name: str) -> int:
    if not shutil.which("ssh"):
        ui.fail("未找到 ssh 命令。")
        return 1
    session = f"claude-{sanitize_session_name(project_name)}"
    remote_cmd = f"cd {quote_remote_path(remote_dir)} && tmux new -As {shlex.quote(session)}"
    ui.step("TMUX", f"正在进入 {host} 的会话 `{session}` ...")
    res = _run(["ssh", "-t", host, remote_cmd])
    return res.returncode


def cmd_attach(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    project_name, host, remote_dir = _resolve_host_and_dir(root, args.host, args.remote_dir)
    return _attach_tmux(host, remote_dir, project_name)


def cmd_down(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    _, host, _ = _resolve_host_and_dir(root, args.host, None)

    ui.banner("cern-claude down", f"停止项目同步与隧道 ({host})")
    mbin, _ = find_mutagen()
    if mbin:
        stop_mutagen_sync(mbin, root, terminate=args.terminate)
    else:
        ui.info("未检测到 Mutagen，跳过同步停止。")

    if os.name == "nt":
        ui.info(f"原生 Windows OpenSSH 无 ControlMaster 进程需关闭 ({host})")
    elif shutil.which("ssh"):
        res_ssh = _run(["ssh", "-O", "exit", host], capture=True)
        if res_ssh.returncode == 0:
            ui.ok(f"已关闭 SSH ControlMaster ({host})")
        else:
            ui.info(f"SSH ControlMaster 未运行 ({host})")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    project_name, host, remote_dir = _resolve_host_and_dir(root, args.host, None)
    session = f"claude-{sanitize_session_name(project_name)}"

    ui.banner("cern-claude status", f"项目={project_name} | 目标={host}:{remote_dir}")
    rows: List[Tuple[str, str, str]] = []

    cfg = load_project_config(root)
    rows.append(("project:config", "OK" if cfg else "WARN", CONFIG_FILENAME if cfg else "未初始化 (cern-claude init)"))

    mbin, msrc = find_mutagen()
    if not mbin:
        rows.append(("local:mutagen", "WARN", "未安装 (cern-claude install-mutagen)"))
    else:
        ok_m, m_out = get_mutagen_project_status(mbin, root)
        summary = m_out.splitlines()[0] if m_out else ("运行中" if ok_m else "无活跃同步会话")
        rows.append((f"mutagen ({msrc})", "OK" if ok_m else "WARN", summary[:72]))

    if shutil.which("ssh"):
        q_sess = shlex.quote(session)
        r = _run(
            ["ssh", "-o", "ConnectTimeout=6", host, f"tmux has-session -t {q_sess} 2>/dev/null && echo ACTIVE || echo INACTIVE"],
            capture=True,
        )
        if r.returncode != 0:
            rows.append((f"remote:tmux ({session})", "FAIL", r.stderr.strip() or "SSH 不可达"))
        else:
            state = r.stdout.strip()
            rows.append((f"remote:tmux ({session})", "OK" if state == "ACTIVE" else "INFO", state))

    ui.print_table(["组件", "状态", "详情"], rows)

    log_path = root / ".claude-run" / "runner.log"
    if log_path.is_file():
        lines = [ln for ln in log_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        if lines:
            print()
            ui.info(f"最近 local-runner 日志 ({log_path}):")
            for ln in lines[-5:]:
                print(f"  {ln}")
    return 0


def cmd_switch(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    res = switch_host(root=root, new_host=args.host, new_remote_dir=args.remote_dir)
    ui.ok(f"已切换远端主机: {res['old_host'] or '(未配置)'} -> {res['new_host']}")
    ui.ok(f"已更新 {res['mutagen_path'].name} 目标: {res['new_host']}:{res['remote_dir']}")
    ui.info("如果此前启动过旧同步会话，建议运行 `cern-claude down --terminate` 后再 `cern-claude open`。")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    _, host, remote_dir = _resolve_host_and_dir(root, args.host, None)

    ui.banner("cern-claude doctor", f"环境与连通性体检 | 项目={root} | 目标={host}")
    rows: List[Tuple[str, str, str]] = []
    has_fail = False

    rows.append(("local:python", "OK", f"{sys.version.split()[0]} ({sys.executable})"))
    for tool in ("ssh", "scp"):
        path = shutil.which(tool)
        if path:
            rows.append((f"local:{tool}", "OK", path))
        else:
            has_fail = True
            rows.append((f"local:{tool}", "FAIL", "未在 PATH 中找到"))

    mbin, msrc = find_mutagen()
    if mbin:
        rows.append(("local:mutagen", "OK", f"[{msrc}] {mbin}"))
    else:
        status = "WARN" if args.local_only else "FAIL"
        if status == "FAIL":
            has_fail = True
        rows.append(("local:mutagen", status, "未安装，运行 `cern-claude install-mutagen` 一键安装"))

    for fname in (CONFIG_FILENAME, "mutagen.yml", "CLAUDE.md", ".gitignore"):
        fpath = root / fname
        if fpath.exists():
            rows.append((f"project:{fname}", "OK", str(fpath.name)))
        else:
            rows.append((f"project:{fname}", "WARN", "缺失，建议运行 `cern-claude init`"))

    if not args.local_only and shutil.which("ssh"):
        remote_dir_expr = quote_remote_path(remote_dir)
        probe = (
            "export PATH=\"$HOME/.local/bin:$PATH\"; "
            "echo \"HOST:$(hostname)\"; "
            "for b in python3 tmux claude pc-run; do "
            "if command -v $b >/dev/null 2>&1; then echo \"$b:OK:$(command -v $b)\"; "
            "else echo \"$b:MISSING:-\"; fi; done; "
            f"if [ -d {remote_dir_expr} ]; then echo 'DIR:OK'; else echo 'DIR:MISSING'; fi"
        )
        r = _run(["ssh", "-o", "ConnectTimeout=8", host, probe], capture=True)
        if r.returncode != 0:
            has_fail = True
            rows.append((f"remote:{host}", "FAIL", r.stderr.strip() or "SSH 连接失败"))
        else:
            rows.append((f"remote:{host}", "OK", "SSH 可达"))
            for line in r.stdout.splitlines():
                parts = line.split(":", 2)
                if parts[0] in ("python3", "tmux", "claude", "pc-run") and len(parts) == 3:
                    st = "OK" if parts[1] == "OK" else ("FAIL" if parts[0] in ("python3", "pc-run") else "WARN")
                    if st == "FAIL":
                        has_fail = True
                    rows.append((f"remote:{parts[0]}", st, parts[2] if parts[1] == "OK" else "未安装，运行 `cern-claude deploy`"))
                elif parts[0] == "DIR":
                    rows.append(("remote:sync_dir", "OK" if parts[1] == "OK" else "WARN", remote_dir))

    ui.print_table(["检查项", "状态", "详情"], rows)
    print()
    if has_fail:
        ui.fail("体检发现阻塞项 [FAIL]，请按上表提示处理。")
        return 1
    ui.ok("全部核心检查项健康！")
    return 0


def cmd_runner(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    cfg = load_project_config(root)
    extra_allow = list(cfg.get("allow", [])) + list(args.allow or [])
    confirm = bool(args.confirm or cfg.get("confirm", False))
    ui.banner("cern-claude runner", f"纯本地白名单执行守护进程 | {root}")
    return run_daemon(
        root=root,
        poll=args.poll,
        extra_allow=extra_allow,
        allow_all=args.allow_all,
        explicit_python=args.python,
        confirm=confirm,
        max_timeout=args.timeout,
        max_age=args.max_age,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cern-claude",
        description="优雅的 CERN / 远程服务器 Claude Code + Mutagen 本地算力协同套件",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    p_inst = sub.add_parser("install-mutagen", help="自动下载或离线解压内置托管 Mutagen 到 ~/.cern-claude/bin")
    p_inst.add_argument("--version", default=DEFAULT_MUTAGEN_VERSION, help=f"Mutagen 版本号 (默认 {DEFAULT_MUTAGEN_VERSION})")
    p_inst.add_argument("--proxy", default=None, help="下载代理地址 (例如 http://127.0.0.1:7890)")
    p_inst.add_argument("--mirror", default=None, help="镜像前缀或含 {asset} 模板 URL")
    p_inst.add_argument("--from-archive", default=None, help="从本地已下载的 .zip / .tar.gz 离线安装")
    p_inst.set_defaults(func=cmd_install_mutagen)

    p_init = sub.add_parser("init", help="在当前项目生成 .cern-claude.json / mutagen.yml / CLAUDE.md")
    p_init.add_argument("--host", default="test-ws", help="SSH 主机别名 (测试期用 test-ws，CERN 用 cern-ws)")
    p_init.add_argument("--remote-dir", default=None, help="远端同步目录 (默认 ~/synced/<项目名>)")
    p_init.add_argument("--root", default=".", help="本地项目根目录")
    p_init.add_argument("--force", action="store_true", help="强制重新生成 mutagen.yml")
    p_init.set_defaults(func=cmd_init)

    p_dep = sub.add_parser("deploy", help="免 sudo 部署单文件 pc-run (CLI+MCP) 到远端 ~/.local/bin/pc-run")
    p_dep.add_argument("--host", default=None, help="目标 SSH 主机别名 (默认读 .cern-claude.json)")
    p_dep.add_argument("--root", default=None, help="项目根目录")
    p_dep.add_argument("--register-mcp", action="store_true", help="顺便为远端 Claude Code 注册 MCP 工具")
    p_dep.set_defaults(func=cmd_deploy)

    p_login = sub.add_parser("login", help="在远端主机交互式登录个人 Claude 账号 (`claude auth login`)")
    p_login.add_argument("--host", default=None, help="SSH 主机别名")
    p_login.add_argument("--root", default=None, help="项目根目录")
    p_login.set_defaults(func=cmd_login)

    p_open = sub.add_parser("open", help="一键启动隧道+Mutagen+后台Runner，并进入远端原生官方 Claude TUI")
    p_open.add_argument("--host", default=None, help="SSH 主机别名")
    p_open.add_argument("--remote-dir", default=None, help="远端同步目录")
    p_open.add_argument("--root", default=None, help="项目根目录")
    p_open.add_argument("--continue", dest="continue_last", action="store_true", help="新开会话时带上 `claude --continue` 续接上次对话")
    p_open.add_argument("--allow", action="append", default=[], help="追加允许的命令名")
    p_open.add_argument("--allow-all", action="store_true", help="允许任意命令 (仅限受信任沙箱)")
    p_open.add_argument("--python", default=None, help="指定本地 Python 解释器路径")
    p_open.add_argument("--poll", type=float, default=0.25, help="队列轮询间隔秒数")
    p_open.add_argument("--timeout", type=float, default=600.0, help="单条命令最长超时秒数")
    p_open.add_argument("--no-ssh-master", action="store_true", help="跳过建立 SSH ControlMaster")
    p_open.add_argument("--no-mutagen", action="store_true", help="跳过自动启动 Mutagen")
    p_open.add_argument("--no-runner", action="store_true", help="不启动后台 local-runner (例如已在另一终端开了 --confirm)")
    p_open.add_argument("claude_args", nargs=argparse.REMAINDER, help="可选在 `--` 后透传额外参数给远端 claude (如 `-- --model ...`)")
    p_open.set_defaults(func=cmd_open)

    p_up = sub.add_parser("up", help="一条命令建立隧道 + 启动 Mutagen + 运行本地白名单 Runner")
    p_up.add_argument("--host", default=None, help="SSH 主机别名")
    p_up.add_argument("--remote-dir", default=None, help="远端同步目录")
    p_up.add_argument("--root", default=None, help="项目根目录")
    p_up.add_argument("--attach", action="store_true", help="后台跑 Runner 并直接进入远端 tmux 会话")
    p_up.add_argument("--confirm", action="store_true", help="每次本地执行前需终端按 y 确认")
    p_up.add_argument("--allow", action="append", default=[], help="追加允许的命令名")
    p_up.add_argument("--allow-all", action="store_true", help="允许任意命令 (仅限受信任沙箱)")
    p_up.add_argument("--python", default=None, help="指定本地 Python 解释器路径")
    p_up.add_argument("--poll", type=float, default=0.25, help="队列轮询间隔秒数")
    p_up.add_argument("--timeout", type=float, default=600.0, help="单条命令最长超时秒数")
    p_up.add_argument("--no-ssh-master", action="store_true", help="跳过建立 SSH ControlMaster")
    p_up.add_argument("--no-mutagen", action="store_true", help="跳过自动启动 Mutagen")
    p_up.set_defaults(func=cmd_up)

    p_att = sub.add_parser("attach", help="直连远端项目对应的持久化 tmux 会话")
    p_att.add_argument("--host", default=None, help="SSH 主机别名")
    p_att.add_argument("--remote-dir", default=None, help="远端同步目录")
    p_att.add_argument("--root", default=None, help="项目根目录")
    p_att.set_defaults(func=cmd_attach)

    p_down = sub.add_parser("down", help="暂停或销毁 Mutagen 同步并关闭 SSH 主控隧道")
    p_down.add_argument("--host", default=None, help="SSH 主机别名")
    p_down.add_argument("--root", default=None, help="项目根目录")
    p_down.add_argument("--terminate", action="store_true", help="彻底销毁 Mutagen 会话而非暂停")
    p_down.set_defaults(func=cmd_down)

    p_sw = sub.add_parser("switch", help="一键切换远端主机别名 (例如从 test-ws 切到 cern-ws)")
    p_sw.add_argument("host", help="新的 SSH 主机别名 (如 cern-ws)")
    p_sw.add_argument("--remote-dir", default=None, help="可选修改远端同步目录")
    p_sw.add_argument("--root", default=None, help="项目根目录")
    p_sw.set_defaults(func=cmd_switch)

    p_doc = sub.add_parser("doctor", help="全链路环境与远端连通性诊断")
    p_doc.add_argument("--host", default=None, help="SSH 主机别名")
    p_doc.add_argument("--root", default=None, help="项目根目录")
    p_doc.add_argument("--local-only", action="store_true", help="仅检查本机工具与脚手架，不连远端")
    p_doc.set_defaults(func=cmd_doctor)

    p_st = sub.add_parser("status", help="查看当前项目 Mutagen 同步、远端 tmux 与最近 Runner 日志")
    p_st.add_argument("--host", default=None, help="SSH 主机别名")
    p_st.add_argument("--root", default=None, help="项目根目录")
    p_st.set_defaults(func=cmd_status)

    p_run = sub.add_parser("runner", help="仅启动本地 PC 白名单执行守护进程")
    p_run.add_argument("--root", default=None, help="项目根目录")
    p_run.add_argument("--confirm", action="store_true", help="每次执行前按 y 确认")
    p_run.add_argument("--allow", action="append", default=[], help="追加允许的命令名")
    p_run.add_argument("--allow-all", action="store_true", help="允许任意命令 (仅限受信任沙箱)")
    p_run.add_argument("--python", default=None, help="指定本地 Python 解释器路径")
    p_run.add_argument("--poll", type=float, default=0.25, help="轮询间隔秒数")
    p_run.add_argument("--timeout", type=float, default=600.0, help="单条命令最长超时秒数")
    p_run.add_argument("--max-age", type=float, default=300.0, help="忽略超过该秒数的旧请求")
    p_run.set_defaults(func=cmd_runner)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    ui.ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
