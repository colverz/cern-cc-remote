"""cern-claude 统一本地 CLI 入口。"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from cern_claude import __version__, ui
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
    stop_mutagen_sync,
)
from cern_claude.protocol import find_project_root, queue_paths
from cern_claude.remote import RemoteHost, render_ssh_config_snippet
from cern_claude.runner import run_daemon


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


def _require_mutagen_bin() -> Optional[str]:
    mbin, source = find_mutagen()
    if mbin:
        label = "内置托管" if source == "managed" else "系统 PATH"
        ui.ok(f"Mutagen ({label}): {mbin}")
        return mbin
    ui.fail("未找到 Mutagen。请先运行 `cern-claude install-mutagen` 或 `cern-claude setup` 一键自动安装。")
    return None


def _remote_cli_source() -> Path:
    return Path(__file__).resolve().parent / "remote_cli.py"


def _maybe_sync_remote_pc_run(remote: RemoteHost, remote_dir: str, project_name: str) -> None:
    """打开会话前快速探测远端 pc-run；若缺失或版本落后则自动增量升级。"""
    if not shutil.which("ssh"):
        return
    probe = remote.probe(remote_dir=remote_dir, project_name=project_name)
    if not probe.get("reachable"):
        return

    expected = f"pc-run {__version__}"
    has_pc_run, _ = probe.get("binaries", {}).get("pc-run", (False, ""))
    cur_ver = str(probe.get("pc_run_version") or "")
    if has_pc_run and expected in cur_ver:
        return

    reason = "缺失" if not has_pc_run else f"版本过期 ({cur_ver or 'unknown'} -> {expected})"
    ui.step("SYNC", f"远端 {remote.host} 上的 `pc-run` {reason}，正在自动热更新 ...")
    src = _remote_cli_source()
    if src.is_file():
        remote.deploy_pc_run(src, register_mcp=False, expected_version=__version__)


def _run_with_background_runner(
    root: Path,
    poll: float,
    extra_allow: List[str],
    allow_all: bool,
    explicit_python: Optional[str],
    max_timeout: float,
    foreground_fn: Callable[[], int],
    bridge_host: Optional[str] = None,
    bridge_remote_dir: Optional[str] = None,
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
    if bridge_host and bridge_remote_dir:
        cmd.extend(["--host", bridge_host, "--remote-dir", bridge_remote_dir])
    else:
        cmd.append("--no-bridge")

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

    popen_kwargs = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    with open(log_path, "w", encoding="utf-8") as lf:
        proc = subprocess.Popen(
            cmd,
            stdout=lf,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env=child_env,
            **popen_kwargs,
        )
        time.sleep(0.25)
        bridge_note = f", SSH Bridge={bridge_host}" if (bridge_host and bridge_remote_dir) else ", 仅文件队列"
        ui.info(f"后台 local-runner 已启动 (PID={proc.pid}{bridge_note}, 日志: {log_path})")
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


# ------------------------------------------------------------------------------
# 核心主流程命令 (setup / open / status / switch / down)
# ------------------------------------------------------------------------------


def cmd_setup(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    ui.banner("cern-claude setup", f"一站式初始化项目 + Mutagen + 远端 pc-run/MCP -> {root}")

    total_steps = 4 if args.login else 3

    # 1. Mutagen 安装检查
    if not args.skip_mutagen:
        ui.step(f"1/{total_steps}", "检查本地托管 Mutagen ...")
        mbin, src = find_mutagen()
        if mbin:
            ui.ok(f"Mutagen 已就绪 ({src}): {mbin}")
        else:
            try:
                install_mutagen(
                    version=args.mutagen_version,
                    proxy=args.proxy,
                    mirror=args.mirror,
                    from_archive=Path(args.from_archive) if args.from_archive else None,
                )
            except Exception as exc:
                ui.fail(f"Mutagen 安装失败: {exc}")
                return 1
    else:
        ui.step(f"1/{total_steps}", "跳过 Mutagen 安装 (--skip-mutagen)")

    # 2. 生成本地项目脚手架
    ui.step(f"2/{total_steps}", "生成项目协同脚手架 (.cern-claude.json / mutagen.yml / CLAUDE.md) ...")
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
    ui.ok(f"已更新协作指令与忽略规则: {res['claude_path'].name}, {res['gitignore_path'].name}")

    # 3. 部署 pc-run 到远端
    remote = RemoteHost(cfg["host"])
    if not args.skip_deploy:
        ui.step(f"3/{total_steps}", f"部署单文件 pc-run v{__version__} 到 {cfg['host']}:~/.local/bin/pc-run ...")
        ok_dep, info = remote.deploy_pc_run(
            remote_cli_src=_remote_cli_source(),
            register_mcp=args.register_mcp,
            expected_version=__version__,
        )
        if not ok_dep:
            return 1
        for bname, present in info.get("binaries", {}).items():
            if present:
                ui.ok(f"远端 {bname} 已就绪")
            else:
                ui.warn(f"远端缺少 `{bname}`，请确认工作站已安装该工具。")
    else:
        ui.step(f"3/{total_steps}", "跳过远端 pc-run 部署 (--skip-deploy)")

    # 4. 可选交互登录 Claude
    if args.login:
        ui.step(f"4/{total_steps}", f"登录远端个人 Claude 账号 ({cfg['host']}) ...")
        rc = remote.login_claude()
        if rc != 0:
            return rc

    print()
    ui.ok(f"准备就绪！下一步运行 `cern-claude open` 即可秒连 {cfg['host']} 并进入原生 Claude TUI。")
    return 0


def cmd_open(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    cfg = load_project_config(root)
    project_name, host, remote_dir = _resolve_host_and_dir(root, args.host, args.remote_dir)
    remote = RemoteHost(host)

    extra_allow = list(cfg.get("allow", [])) + list(args.allow or [])

    ui.banner("cern-claude open", f"项目={project_name} | 远端={host}:{remote_dir}")

    if not args.no_ssh_master:
        remote.ensure_master()

    if not args.no_mutagen:
        mbin = _require_mutagen_bin()
        if not mbin or not ensure_mutagen_sync(mbin, root, host, remote_dir):
            return 1

    _maybe_sync_remote_pc_run(remote, remote_dir, project_name)

    extra_claude = list(args.claude_args or [])
    if extra_claude and extra_claude[0] == "--":
        extra_claude = extra_claude[1:]

    launch_claude = not bool(getattr(args, "shell", False))

    def _launch_cc() -> int:
        return remote.open_tmux(
            remote_dir=remote_dir,
            project_name=project_name,
            launch_claude=launch_claude,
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
        bridge_host=None if args.no_bridge else host,
        bridge_remote_dir=None if args.no_bridge else remote_dir,
    )


def cmd_status(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    project_name, host, remote_dir = _resolve_host_and_dir(root, args.host, None)
    session = f"claude-{sanitize_session_name(project_name)}"
    deep = bool(getattr(args, "deep", False))
    local_only = bool(getattr(args, "local_only", False))

    ui.banner(
        "cern-claude status" + (" --deep" if deep else ""),
        f"项目={project_name} | 目标={host}:{remote_dir}",
    )
    rows: List[Tuple[str, str, str]] = []
    has_fail = False

    if deep:
        rows.append(("local:python", "OK", f"{sys.version.split()[0]} ({sys.executable})"))
        for tool in ("ssh", "scp"):
            path = shutil.which(tool)
            if path:
                rows.append((f"local:{tool}", "OK", path))
            else:
                has_fail = True
                rows.append((f"local:{tool}", "FAIL", "未在 PATH 中找到"))

    cfg = load_project_config(root)
    rows.append(("project:config", "OK" if cfg else "WARN", CONFIG_FILENAME if cfg else "未初始化 (cern-claude setup)"))
    if deep:
        for fname in ("mutagen.yml", "CLAUDE.md", ".gitignore"):
            fpath = root / fname
            rows.append((f"project:{fname}", "OK" if fpath.exists() else "WARN", fname if fpath.exists() else "缺失"))

    mbin, msrc = find_mutagen()
    if not mbin:
        st = "FAIL" if (deep and not local_only) else "WARN"
        if st == "FAIL":
            has_fail = True
        rows.append(("local:mutagen", st, "未安装 (cern-claude setup / install-mutagen)"))
    else:
        ok_m, m_out = get_mutagen_project_status(mbin, root)
        summary = m_out.splitlines()[0] if m_out else ("运行中" if ok_m else "无活跃同步会话")
        rows.append((f"mutagen ({msrc})", "OK" if ok_m else "WARN", summary[:72]))

    if not local_only and shutil.which("ssh"):
        remote = RemoteHost(host)
        probe = remote.probe(remote_dir=remote_dir, project_name=project_name)
        if not probe["reachable"]:
            has_fail = True
            rows.append((f"remote:{host}", "FAIL", probe["error"] or "SSH 不可达"))
        else:
            if deep:
                rows.append((f"remote:{host}", "OK", f"hostname={probe['hostname']}"))
                for bname in ("python3", "tmux", "claude", "pc-run"):
                    present, bpath = probe["binaries"].get(bname, (False, "-"))
                    st = "OK" if present else ("FAIL" if bname in ("python3", "pc-run") else "WARN")
                    if st == "FAIL":
                        has_fail = True
                    extra = f" ({probe['pc_run_version']})" if (bname == "pc-run" and present and probe["pc_run_version"]) else ""
                    rows.append((f"remote:{bname}", st, f"{bpath}{extra}" if present else "未安装"))
                rows.append(("remote:sync_dir", "OK" if probe["sync_dir_exists"] else "WARN", remote_dir))
            else:
                ver = probe["pc_run_version"] or "缺失"
                has_pc, _ = probe["binaries"].get("pc-run", (False, ""))
                rows.append(("remote:pc-run", "OK" if has_pc else "WARN", ver))

            tmux_state = "ACTIVE" if probe["tmux_active"] else "INACTIVE"
            rows.append((f"remote:tmux ({session})", "OK" if probe["tmux_active"] else "INFO", tmux_state))

    ui.print_table(["组件", "状态", "详情"], rows)

    log_path = root / ".claude-run" / "runner.log"
    if log_path.is_file():
        lines = [ln for ln in log_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        if lines:
            print()
            ui.info(f"最近 local-runner 日志 ({log_path}):")
            for ln in lines[-5:]:
                print(f"  {ln}")

    if deep:
        print()
        if has_fail:
            ui.fail("深度体检发现阻塞项 [FAIL]，请按上表提示处理。")
            return 1
        ui.ok("全部核心检查项健康！")
    return 1 if has_fail else 0


def cmd_switch(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    res = switch_host(root=root, new_host=args.host, new_remote_dir=args.remote_dir)
    ui.ok(f"已切换远端主机: {res['old_host'] or '(未配置)'} -> {res['new_host']}")
    ui.ok(f"已更新 {res['mutagen_path'].name} 目标: {res['new_host']}:{res['remote_dir']}")
    if getattr(args, "deploy", False):
        RemoteHost(res["new_host"]).deploy_pc_run(_remote_cli_source(), register_mcp=True, expected_version=__version__)
    ui.info("如果此前启动过旧同步会话，建议运行 `cern-claude down --terminate` 后再 `cern-claude open`。")
    return 0


def cmd_down(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    _, host, _ = _resolve_host_and_dir(root, args.host, None)

    ui.banner("cern-claude down", f"停止项目同步与隧道 ({host})")
    mbin, _ = find_mutagen()
    if mbin:
        stop_mutagen_sync(mbin, root, terminate=args.terminate)
    else:
        ui.info("未检测到 Mutagen，跳过同步停止。")

    RemoteHost(host).close_master()
    return 0


# ------------------------------------------------------------------------------
# 高级 / 兼容子命令 (init / deploy / login / install-mutagen / doctor / up / attach / runner / ssh-config)
# ------------------------------------------------------------------------------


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
    ui.info("提示: 新版推荐直接使用 `cern-claude setup` 一步完成 init + mutagen + deploy。")
    return 0


def cmd_deploy(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    _, host, _ = _resolve_host_and_dir(root, args.host, None)
    ui.banner("cern-claude deploy", f"免 sudo 部署 pc-run v{__version__} (CLI + MCP + Bridge) 至 {host}:~/.local/bin/pc-run")
    ok_dep, info = RemoteHost(host).deploy_pc_run(
        remote_cli_src=_remote_cli_source(),
        register_mcp=args.register_mcp,
        expected_version=__version__,
    )
    if not ok_dep:
        return 1
    for bname, present in info.get("binaries", {}).items():
        if present:
            ui.ok(f"远端 {bname} 已就绪")
        else:
            ui.warn(f"远端缺少 `{bname}`，请按 QUICKSTART.md 安装。")
    print()
    ui.ok(f"部署完成！运行 `cern-claude status --deep --host {host}` 可做全链路自检。")
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    _, host, _ = _resolve_host_and_dir(root, args.host, None)
    return RemoteHost(host).login_claude()


def cmd_doctor(args: argparse.Namespace) -> int:
    setattr(args, "deep", True)
    return cmd_status(args)


def cmd_up(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    cfg = load_project_config(root)
    project_name, host, remote_dir = _resolve_host_and_dir(root, args.host, args.remote_dir)
    remote = RemoteHost(host)

    extra_allow = list(cfg.get("allow", [])) + list(args.allow or [])
    confirm = bool(args.confirm or cfg.get("confirm", False))

    ui.banner("cern-claude up", f"项目={project_name} | 远端={host}:{remote_dir}")

    if not args.no_ssh_master:
        remote.ensure_master()
    mbin: Optional[str] = None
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
            bridge_host=None if args.no_bridge else host,
            bridge_remote_dir=None if args.no_bridge else remote_dir,
            mutagen_bin=mbin,
        )

    if confirm:
        ui.warn("--attach 模式下后台 Runner 不便阻塞输入确认，建议单独终端运行 `cern-claude runner --confirm`。")

    return _run_with_background_runner(
        root=root,
        poll=args.poll,
        extra_allow=extra_allow,
        allow_all=args.allow_all,
        explicit_python=args.python,
        max_timeout=args.timeout,
        foreground_fn=lambda: remote.open_tmux(remote_dir=remote_dir, project_name=project_name, launch_claude=False),
        bridge_host=None if args.no_bridge else host,
        bridge_remote_dir=None if args.no_bridge else remote_dir,
    )


def cmd_attach(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    project_name, host, remote_dir = _resolve_host_and_dir(root, args.host, args.remote_dir)
    return RemoteHost(host).open_tmux(remote_dir=remote_dir, project_name=project_name, launch_claude=False)


def cmd_runner(args: argparse.Namespace) -> int:
    root = find_project_root(Path.cwd(), Path(args.root) if args.root else None)
    cfg = load_project_config(root)
    _, host, remote_dir = _resolve_host_and_dir(root, args.host, args.remote_dir)

    extra_allow = list(cfg.get("allow", [])) + list(args.allow or [])
    confirm = bool(args.confirm or cfg.get("confirm", False))
    mbin, _ = find_mutagen()

    use_bridge = not bool(args.no_bridge)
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
        bridge_host=host if use_bridge else None,
        bridge_remote_dir=remote_dir if use_bridge else None,
        mutagen_bin=mbin,
    )


def cmd_ssh_config(args: argparse.Namespace) -> int:
    mode = "test" if args.test else "cern"
    print(render_ssh_config_snippet(mode=mode), end="")
    return 0


# ------------------------------------------------------------------------------
# CLI 参数解析
# ------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cern-claude",
        description="优雅的 CERN / 远程服务器 Claude Code + Mutagen + SSH Bridge 本地算力协同套件",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    # --- 核心 5 命令 ---
    p_setup = sub.add_parser("setup", help="[核心] 一站式完成 Mutagen 安装、项目初始化与远端 pc-run/MCP 部署")
    p_setup.add_argument("--host", default="test-ws", help="SSH 主机别名 (默认 test-ws，CERN 用 cern-ws)")
    p_setup.add_argument("--remote-dir", default=None, help="远端同步目录 (默认 ~/synced/<项目名>)")
    p_setup.add_argument("--root", default=".", help="本地项目根目录")
    p_setup.add_argument("--force", action="store_true", help="强制重新生成 mutagen.yml")
    p_setup.add_argument("--mutagen-version", default=DEFAULT_MUTAGEN_VERSION, help="指定 Mutagen 版本号")
    p_setup.add_argument("--proxy", default=None, help="Mutagen 下载代理地址")
    p_setup.add_argument("--mirror", default=None, help="Mutagen 下载镜像模板")
    p_setup.add_argument("--from-archive", default=None, help="从本地离线压缩包安装 Mutagen")
    p_setup.add_argument("--skip-mutagen", action="store_true", help="跳过本地 Mutagen 安装检查")
    p_setup.add_argument("--skip-deploy", action="store_true", help="跳过远端 pc-run 部署")
    p_setup.add_argument("--register-mcp", dest="register_mcp", action="store_true", default=True, help="为远端 Claude 注册 MCP (默认开启)")
    p_setup.add_argument("--no-register-mcp", dest="register_mcp", action="store_false", help="跳过 MCP 注册")
    p_setup.add_argument("--login", action="store_true", help="部署完成后顺便进入远端 `claude auth login`")
    p_setup.set_defaults(func=cmd_setup)

    p_open = sub.add_parser("open", help="[核心] 一键启动 SSH Bridge + Mutagen + Runner，并进入远端原生 Claude TUI")
    p_open.add_argument("--host", default=None, help="SSH 主机别名")
    p_open.add_argument("--remote-dir", default=None, help="远端同步目录")
    p_open.add_argument("--root", default=None, help="项目根目录")
    p_open.add_argument("--continue", dest="continue_last", action="store_true", help="带 `claude --continue` 续接上次对话")
    p_open.add_argument("--shell", action="store_true", help="仅进入远端持久化 tmux Shell，不自动启动 claude")
    p_open.add_argument("--allow", action="append", default=[], help="追加允许的命令名")
    p_open.add_argument("--allow-all", action="store_true", help="允许任意命令 (仅限受信任沙箱)")
    p_open.add_argument("--python", default=None, help="指定本地 Python 解释器路径")
    p_open.add_argument("--poll", type=float, default=0.25, help="文件队列回退轮询间隔秒数")
    p_open.add_argument("--timeout", type=float, default=600.0, help="单条命令最长超时秒数")
    p_open.add_argument("--no-ssh-master", action="store_true", help="跳过建立 SSH ControlMaster")
    p_open.add_argument("--no-mutagen", action="store_true", help="跳过自动启动 Mutagen")
    p_open.add_argument("--no-runner", action="store_true", help="不启动后台 local-runner")
    p_open.add_argument("--no-bridge", action="store_true", help="禁用 SSH Socket Bridge，退回纯 Mutagen 文件队列")
    p_open.add_argument("claude_args", nargs=argparse.REMAINDER, help="可选在 `--` 后透传额外参数给远端 claude")
    p_open.set_defaults(func=cmd_open)

    p_st = sub.add_parser("status", help="[核心] 查看项目同步、远端 pc-run/tmux 与 Runner 日志 (--deep 全链路体检)")
    p_st.add_argument("--host", default=None, help="SSH 主机别名")
    p_st.add_argument("--root", default=None, help="项目根目录")
    p_st.add_argument("--deep", action="store_true", help="执行全链路深度体检 (含本地工具链、远端依赖与版本检查)")
    p_st.add_argument("--local-only", action="store_true", help="仅检查本机工具与脚手架，不连远端")
    p_st.set_defaults(func=cmd_status)

    p_sw = sub.add_parser("switch", help="[核心] 一键切换远端主机别名 (如从 test-ws 切到 cern-ws)")
    p_sw.add_argument("host", help="新的 SSH 主机别名 (如 cern-ws)")
    p_sw.add_argument("--remote-dir", default=None, help="可选修改远端同步目录")
    p_sw.add_argument("--root", default=None, help="项目根目录")
    p_sw.add_argument("--deploy", action="store_true", help="切换后顺便向新主机部署 pc-run 与 MCP")
    p_sw.set_defaults(func=cmd_switch)

    p_down = sub.add_parser("down", help="[核心] 暂停或销毁 Mutagen 同步并关闭 SSH 主控隧道")
    p_down.add_argument("--host", default=None, help="SSH 主机别名")
    p_down.add_argument("--root", default=None, help="项目根目录")
    p_down.add_argument("--terminate", action="store_true", help="彻底销毁 Mutagen 会话而非暂停")
    p_down.set_defaults(func=cmd_down)

    # --- 高级 / 兼容别名子命令 ---
    p_inst = sub.add_parser("install-mutagen", help="[分步] 自动下载或离线解压内置托管 Mutagen 到 ~/.cern-claude/bin")
    p_inst.add_argument("--version", default=DEFAULT_MUTAGEN_VERSION, help=f"Mutagen 版本号 (默认 {DEFAULT_MUTAGEN_VERSION})")
    p_inst.add_argument("--proxy", default=None, help="下载代理地址")
    p_inst.add_argument("--mirror", default=None, help="镜像前缀或含 {asset} 模板 URL")
    p_inst.add_argument("--from-archive", default=None, help="从本地已下载的 .zip / .tar.gz 离线安装")
    p_inst.set_defaults(func=cmd_install_mutagen)

    p_init = sub.add_parser("init", help="[分步] 仅在当前项目生成 .cern-claude.json / mutagen.yml / CLAUDE.md")
    p_init.add_argument("--host", default="test-ws", help="SSH 主机别名")
    p_init.add_argument("--remote-dir", default=None, help="远端同步目录")
    p_init.add_argument("--root", default=".", help="本地项目根目录")
    p_init.add_argument("--force", action="store_true", help="强制重新生成 mutagen.yml")
    p_init.set_defaults(func=cmd_init)

    p_dep = sub.add_parser("deploy", help="[分步] 仅部署单文件 pc-run 到远端 ~/.local/bin/pc-run")
    p_dep.add_argument("--host", default=None, help="目标 SSH 主机别名")
    p_dep.add_argument("--root", default=None, help="项目根目录")
    p_dep.add_argument("--register-mcp", action="store_true", help="顺便为远端 Claude Code 注册 MCP 工具")
    p_dep.set_defaults(func=cmd_deploy)

    p_login = sub.add_parser("login", help="[分步] 在远端主机交互式登录个人 Claude 账号 (`claude auth login`)")
    p_login.add_argument("--host", default=None, help="SSH 主机别名")
    p_login.add_argument("--root", default=None, help="项目根目录")
    p_login.set_defaults(func=cmd_login)

    p_doc = sub.add_parser("doctor", help="[兼容] 等价于 `status --deep`，执行全链路环境与远端诊断")
    p_doc.add_argument("--host", default=None, help="SSH 主机别名")
    p_doc.add_argument("--root", default=None, help="项目根目录")
    p_doc.add_argument("--local-only", action="store_true", help="仅检查本机工具与脚手架，不连远端")
    p_doc.set_defaults(func=cmd_doctor)

    p_up = sub.add_parser("up", help="[兼容] 启动 Mutagen + 前台 Runner (或 --attach 进远端 shell)")
    p_up.add_argument("--host", default=None, help="SSH 主机别名")
    p_up.add_argument("--remote-dir", default=None, help="远端同步目录")
    p_up.add_argument("--root", default=None, help="项目根目录")
    p_up.add_argument("--attach", action="store_true", help="后台跑 Runner 并进入远端 tmux Shell")
    p_up.add_argument("--confirm", action="store_true", help="每次本地执行前需终端按 y 确认")
    p_up.add_argument("--allow", action="append", default=[], help="追加允许的命令名")
    p_up.add_argument("--allow-all", action="store_true", help="允许任意命令 (仅限受信任沙箱)")
    p_up.add_argument("--python", default=None, help="指定本地 Python 解释器路径")
    p_up.add_argument("--poll", type=float, default=0.25, help="队列轮询间隔秒数")
    p_up.add_argument("--timeout", type=float, default=600.0, help="单条命令最长超时秒数")
    p_up.add_argument("--no-ssh-master", action="store_true", help="跳过建立 SSH ControlMaster")
    p_up.add_argument("--no-mutagen", action="store_true", help="跳过自动启动 Mutagen")
    p_up.add_argument("--no-bridge", action="store_true", help="禁用 SSH Socket Bridge")
    p_up.set_defaults(func=cmd_up)

    p_att = sub.add_parser("attach", help="[兼容] 等价于 `open --shell --no-runner` 前的直连 tmux")
    p_att.add_argument("--host", default=None, help="SSH 主机别名")
    p_att.add_argument("--remote-dir", default=None, help="远端同步目录")
    p_att.add_argument("--root", default=None, help="项目根目录")
    p_att.set_defaults(func=cmd_attach)

    p_run = sub.add_parser("runner", help="[高级] 仅启动本地 PC 白名单执行守护进程 (+ SSH Bridge)")
    p_run.add_argument("--root", default=None, help="项目根目录")
    p_run.add_argument("--host", default=None, help="用于主动建立 SSH Bridge 的远端主机别名")
    p_run.add_argument("--remote-dir", default=None, help="远端同步目录")
    p_run.add_argument("--no-bridge", action="store_true", help="禁用 SSH Socket Bridge，仅监听 .claude-run/")
    p_run.add_argument("--confirm", action="store_true", help="每次执行前按 y 确认")
    p_run.add_argument("--allow", action="append", default=[], help="追加允许的命令名")
    p_run.add_argument("--allow-all", action="store_true", help="允许任意命令 (仅限受信任沙箱)")
    p_run.add_argument("--python", default=None, help="指定本地 Python 解释器路径")
    p_run.add_argument("--poll", type=float, default=0.25, help="队列轮询间隔秒数")
    p_run.add_argument("--timeout", type=float, default=600.0, help="单条命令最长超时秒数")
    p_run.add_argument("--max-age", type=float, default=300.0, help="清理启动前超过该秒数的遗留请求")
    p_run.set_defaults(func=cmd_runner)

    p_ssh = sub.add_parser("ssh-config", help="[工具] 输出可追加到 ~/.ssh/config 的标准主机配置模板")
    g_ssh = p_ssh.add_mutually_exclusive_group()
    g_ssh.add_argument("--cern", action="store_true", help="输出 CERN lxtunnel 双跳工作站模板 (默认)")
    g_ssh.add_argument("--test", action="store_true", help="输出通用单跳测试服务器模板")
    p_ssh.set_defaults(func=cmd_ssh_config)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    ui.ensure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))
