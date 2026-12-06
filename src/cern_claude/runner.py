"""本地 PC 端白名单执行守护进程。"""

from __future__ import annotations

import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from cern_claude import ui
from cern_claude.mutagen_mgr import quote_remote_path
from cern_claude.protocol import (
    DEFAULT_ALLOWLIST,
    atomic_write_json,
    is_within_root,
    queue_paths,
    read_json_safely,
    truncate_tail,
)


def resolve_python(root: Path, explicit_python: Optional[str] = None) -> str:
    if explicit_python:
        return str(Path(explicit_python).expanduser())

    candidates = [
        root / ".venv" / "Scripts" / "python.exe",
        root / ".venv" / "bin" / "python",
        root / "venv" / "Scripts" / "python.exe",
        root / "venv" / "bin" / "python",
    ]
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return sys.executable


def resolve_command(
    argv: List[str],
    python_exe: str,
    allowlist: Set[str],
    allow_all: bool,
) -> Tuple[Optional[List[str]], Optional[str]]:
    if not argv:
        return None, "Empty command argv"

    raw_cmd = argv[0]
    if not allow_all:
        if "/" in raw_cmd or "\\" in raw_cmd:
            return None, f"Command path not allowed in whitelist mode: {raw_cmd}"
        cmd_key = raw_cmd.lower()
        if cmd_key.endswith(".exe"):
            cmd_key = cmd_key[:-4]
        if cmd_key not in allowlist:
            return (
                None,
                f"Command '{raw_cmd}' blocked (not in allowlist: {sorted(allowlist)}). "
                f"Use --allow {raw_cmd} on cern-claude runner/up if trusted.",
            )
    else:
        cmd_key = raw_cmd.lower()

    if cmd_key in ("python", "python3"):
        return [python_exe, *argv[1:]], None

    if cmd_key == "pytest":
        py_dir = Path(python_exe).parent
        venv_pytest = py_dir / ("pytest.exe" if os.name == "nt" else "pytest")
        if venv_pytest.is_file():
            return [str(venv_pytest), *argv[1:]], None
        return [python_exe, "-m", "pytest", *argv[1:]], None

    resolved_bin = shutil.which(raw_cmd)
    if resolved_bin is None and not allow_all:
        return None, f"Allowed command '{raw_cmd}' was not found in local PATH."
    return [resolved_bin or raw_cmd, *argv[1:]], None


def _timestamp() -> str:
    return datetime.now().strftime("%H:%M:%S")


def execute_request_dict(
    req: Dict[str, Any],
    root: Path,
    python_exe: str,
    allowlist: Set[str],
    allow_all: bool,
    confirm: bool,
    max_timeout: float,
    quiet: bool = False,
    pre_exec_hook: Optional[Callable[[], None]] = None,
) -> Dict[str, Any]:
    """执行单条白名单请求并返回标准响应字典（无队列文件副作用，供文件队列与 SSH Bridge 复用）。"""
    req_id = str(req.get("id") or "")
    req_type = req.get("type", "exec")

    if req_type == "ping":
        if not quiet:
            ui.ok(f"{_timestamp()} PING <- {req_id}")
        return {
            "id": req_id,
            "exit_code": 0,
            "stdout": "PONG",
            "stderr": "",
            "duration_sec": 0.0,
            "truncated": False,
            "info": {
                "os": f"{platform.system()} {platform.release()}",
                "python": python_exe,
                "allowlist": sorted(allowlist) if not allow_all else ["*ALL*"],
            },
        }

    argv = req.get("argv") or []
    rel_cwd = str(req.get("cwd") or ".")
    req_timeout = min(float(req.get("timeout_sec", 300.0)), max_timeout)

    target_cwd = (root / rel_cwd).resolve()
    if not is_within_root(root, target_cwd) or not target_cwd.is_dir():
        return {
            "id": req_id,
            "exit_code": 2,
            "stdout": "",
            "stderr": f"[local-runner] Invalid cwd outside project root or missing: {rel_cwd}",
            "duration_sec": 0.0,
            "truncated": False,
        }

    resolved_argv, err_msg = resolve_command(argv, python_exe, allowlist, allow_all)
    if err_msg or resolved_argv is None:
        if not quiet:
            ui.warn(f"{_timestamp()} BLOCKED ({req_id}): {' '.join(argv)} -> {err_msg}")
        return {
            "id": req_id,
            "exit_code": 126,
            "stdout": "",
            "stderr": f"[local-runner] {err_msg}",
            "duration_sec": 0.0,
            "truncated": False,
        }

    cmd_display = " ".join(argv)
    if not quiet:
        ui.step("EXEC", f"{_timestamp()} cwd={rel_cwd} :: {cmd_display}")

    if confirm:
        try:
            ans = input("[local-runner] Allow execution on local PC? [y/N]: ").strip().lower()
        except EOFError:
            ans = "n"
        if ans not in ("y", "yes"):
            if not quiet:
                ui.warn("Rejected by local user.")
            return {
                "id": req_id,
                "exit_code": 126,
                "stdout": "",
                "stderr": "[local-runner] Rejected by local user confirmation.",
                "duration_sec": 0.0,
                "truncated": False,
            }

    if pre_exec_hook is not None:
        try:
            pre_exec_hook()
        except Exception as exc:
            if not quiet:
                ui.warn(f"预执行钩子告警（继续执行）: {exc}")

    env = {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
    }

    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            resolved_argv,
            cwd=str(target_cwd),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=req_timeout,
            shell=False,
            env=env,
        )
        duration = time.monotonic() - t0
        stdout_raw = proc.stdout or ""
        stderr_raw = proc.stderr or ""
        exit_code = proc.returncode
    except subprocess.TimeoutExpired as exc:
        duration = time.monotonic() - t0
        stdout_raw = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        stderr_raw = ((exc.stderr or "") if isinstance(exc.stderr, str) else "") + (
            f"\n[local-runner] Command timed out after {req_timeout:.1f}s."
        )
        exit_code = 124
    except OSError as exc:
        duration = time.monotonic() - t0
        stdout_raw = ""
        stderr_raw = f"[local-runner] Failed to start process: {exc}"
        exit_code = 127

    if not quiet:
        if stdout_raw:
            print(stdout_raw, end="" if stdout_raw.endswith("\n") else "\n")
        if stderr_raw:
            print(stderr_raw, file=sys.stderr, end="" if stderr_raw.endswith("\n") else "\n")
        status_msg = f"{_timestamp()} DONE ({req_id}) exit={exit_code} time={duration:.2f}s"
        if exit_code == 0:
            ui.ok(status_msg)
        else:
            ui.warn(status_msg)

    out_trunc, t1 = truncate_tail(stdout_raw)
    err_trunc, t2 = truncate_tail(stderr_raw)

    return {
        "id": req_id,
        "exit_code": exit_code,
        "stdout": out_trunc,
        "stderr": err_trunc,
        "duration_sec": round(duration, 3),
        "truncated": t1 or t2,
    }


def handle_request(
    req_path: Path,
    results_dir: Path,
    root: Path,
    python_exe: str,
    allowlist: Set[str],
    allow_all: bool,
    confirm: bool,
    max_timeout: float,
    quiet: bool = False,
) -> None:
    req = read_json_safely(req_path)
    if req is None:
        return

    req_id = str(req.get("id") or req_path.stem)
    req_payload = {**req, "id": req_id}
    res = execute_request_dict(
        req=req_payload,
        root=root,
        python_exe=python_exe,
        allowlist=allowlist,
        allow_all=allow_all,
        confirm=confirm,
        max_timeout=max_timeout,
        quiet=quiet,
    )
    atomic_write_json(results_dir / f"{req_id}.json", res)


def flush_mutagen_project(
    mutagen_bin: str,
    root: Path,
    timeout: float = 10.0,
    quiet: bool = False,
) -> bool:
    """在 SSH Bridge 执行前触发一次快速 Mutagen flush，保证远端代码修改已落盘到本地 PC。"""
    try:
        proc = subprocess.run(
            [mutagen_bin, "project", "flush"],
            cwd=str(root),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if proc.returncode != 0 and not quiet:
            ui.warn(f"mutagen project flush 返回 {proc.returncode}: {proc.stderr.strip()}")
        return proc.returncode == 0
    except subprocess.TimeoutExpired:
        if not quiet:
            ui.warn(f"mutagen project flush 超时 ({timeout:.0f}s)，按当前本地磁盘继续执行。")
        return False
    except OSError as exc:
        if not quiet:
            ui.warn(f"mutagen project flush 执行失败: {exc}")
        return False


def run_ssh_bridge_loop(
    host: str,
    remote_dir: str,
    root: Path,
    python_exe: str,
    allowlist: Set[str],
    allow_all: bool,
    confirm: bool,
    max_timeout: float,
    mutagen_bin: Optional[str] = None,
    stop_event: Optional[threading.Event] = None,
    quiet: bool = False,
    proc_holder: Optional[List[Optional[subprocess.Popen]]] = None,
) -> None:
    """由本地 PC 主动出站建立长连接 `ssh <host> pc-run --bridge`，断线后自动重连。"""
    remote_root_expr = quote_remote_path(remote_dir)
    remote_cmd = (
        'export PATH="$HOME/.local/bin:$PATH"; '
        f"exec pc-run --bridge --root {remote_root_expr}"
    )

    def _sleep(sec: float) -> bool:
        if stop_event is not None:
            return stop_event.wait(sec)
        time.sleep(sec)
        return False

    while stop_event is None or not stop_event.is_set():
        proc: Optional[subprocess.Popen] = None
        try:
            proc = subprocess.Popen(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ServerAliveInterval=30",
                    "-o",
                    "ServerAliveCountMax=3",
                    host,
                    remote_cmd,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            if proc_holder is not None:
                proc_holder[0] = proc

            def _flush_hook() -> None:
                if mutagen_bin:
                    flush_mutagen_project(mutagen_bin, root, timeout=10.0, quiet=quiet)

            while stop_event is None or not stop_event.is_set():
                assert proc.stdout is not None
                line = proc.stdout.readline()
                if not line:
                    break
                raw = line.strip()
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("type") == "bridge_ready":
                    if not quiet:
                        ui.ok(
                            f"SSH Bridge 已就绪 ({host} -> {msg.get('socket', 'unix-sock')}, "
                            f"{msg.get('version', '?')})"
                        )
                    continue

                req_type = msg.get("type", "exec")
                hook = _flush_hook if (req_type == "exec" and mutagen_bin) else None
                res = execute_request_dict(
                    req=msg,
                    root=root,
                    python_exe=python_exe,
                    allowlist=allowlist,
                    allow_all=allow_all,
                    confirm=confirm,
                    max_timeout=max_timeout,
                    quiet=quiet,
                    pre_exec_hook=hook,
                )
                assert proc.stdin is not None
                proc.stdin.write(json.dumps(res, ensure_ascii=False) + "\n")
                proc.stdin.flush()

            if proc.stderr is not None and not (stop_event is not None and stop_event.is_set()):
                err_txt = proc.stderr.read().strip()
                if err_txt and not quiet:
                    ui.warn(f"SSH Bridge 断开 ({host}): {err_txt.splitlines()[-1]}")
        except (OSError, BrokenPipeError) as exc:
            if not quiet and not (stop_event is not None and stop_event.is_set()):
                ui.warn(f"SSH Bridge 异常 ({host}): {exc}")
        finally:
            if proc_holder is not None:
                proc_holder[0] = None
            if proc is not None:
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    try:
                        if stream is not None:
                            stream.close()
                    except OSError:
                        pass
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=1.0)

        if stop_event is not None and stop_event.is_set():
            break
        if _sleep(2.0):
            break


def run_daemon(
    root: Path,
    poll: float = 0.25,
    extra_allow: Iterable[str] = (),
    allow_all: bool = False,
    explicit_python: Optional[str] = None,
    confirm: bool = False,
    max_timeout: float = 600.0,
    max_age: float = 300.0,
    stop_event: Optional[threading.Event] = None,
    quiet: bool = False,
    bridge_host: Optional[str] = None,
    bridge_remote_dir: Optional[str] = None,
    mutagen_bin: Optional[str] = None,
) -> int:
    ui.ensure_utf8_stdio()
    root = root.resolve()
    if not root.is_dir():
        ui.fail(f"项目根目录不存在: {root}")
        return 1

    requests_dir, results_dir = queue_paths(root)
    requests_dir.mkdir(parents=True, exist_ok=True)
    results_dir.mkdir(parents=True, exist_ok=True)

    allowlist = set(DEFAULT_ALLOWLIST)
    for item in extra_allow:
        cleaned = item.strip().lower()
        if cleaned:
            allowlist.add(cleaned)

    python_exe = resolve_python(root, explicit_python)

    # 启动时按本地文件 mtime 清理遗留过期请求，避免跨机器时钟偏差导致新请求被误判过期
    processed: Set[str] = set()
    now = time.time()
    for existing in sorted(requests_dir.glob("*.json")):
        try:
            mtime = existing.stat().st_mtime
        except OSError:
            continue
        if now - mtime > max_age:
            processed.add(existing.stem)
            try:
                existing.unlink(missing_ok=True)
            except OSError:
                pass
    for old_res in sorted(results_dir.glob("*.json")):
        try:
            if now - old_res.stat().st_mtime > max_age:
                old_res.unlink(missing_ok=True)
        except OSError:
            pass

    if not quiet:
        ui.info(f"监听项目目录: {root}")
        ui.info(f"本地 Python:  {python_exe}")
        ui.info(f"白名单命令:   {'*ALL*' if allow_all else ', '.join(sorted(allowlist))}")
        bridge_label = f"ON ({bridge_host}:{bridge_remote_dir})" if (bridge_host and bridge_remote_dir) else "OFF (仅 .claude-run 文件队列)"
        ui.info(f"SSH Bridge:   {bridge_label}")
        ui.info(f"手动确认模式: {'ON' if confirm else 'OFF'} | 按 Ctrl+C 停止")

    internal_stop = stop_event or threading.Event()
    bridge_thread: Optional[threading.Thread] = None
    bridge_proc_holder: List[Optional[subprocess.Popen]] = [None]

    if bridge_host and bridge_remote_dir and shutil.which("ssh"):
        bridge_thread = threading.Thread(
            target=run_ssh_bridge_loop,
            kwargs={
                "host": bridge_host,
                "remote_dir": bridge_remote_dir,
                "root": root,
                "python_exe": python_exe,
                "allowlist": allowlist,
                "allow_all": allow_all,
                "confirm": confirm,
                "max_timeout": max_timeout,
                "mutagen_bin": mutagen_bin,
                "stop_event": internal_stop,
                "quiet": quiet,
                "proc_holder": bridge_proc_holder,
            },
            daemon=True,
        )
        bridge_thread.start()

    # 若主线程收到 SIGTERM，及时唤醒退出并关闭 SSH Bridge 子进程
    prev_sigterm = None
    can_sigterm = threading.current_thread() is threading.main_thread() and hasattr(signal, "SIGTERM")
    if can_sigterm:
        def _handle_sigterm(_signum: int, _frame: Any) -> None:
            internal_stop.set()
            p = bridge_proc_holder[0]
            if p is not None and p.poll() is None:
                try:
                    p.terminate()
                except OSError:
                    pass

        try:
            prev_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)
        except (ValueError, OSError):
            can_sigterm = False

    try:
        while not internal_stop.is_set():
            for req_path in sorted(requests_dir.glob("*.json")):
                req_id = req_path.stem
                if req_id in processed:
                    continue
                if (results_dir / f"{req_id}.json").exists():
                    processed.add(req_id)
                    continue
                processed.add(req_id)
                handle_request(
                    req_path=req_path,
                    results_dir=results_dir,
                    root=root,
                    python_exe=python_exe,
                    allowlist=allowlist,
                    allow_all=allow_all,
                    confirm=confirm,
                    max_timeout=max_timeout,
                    quiet=quiet,
                )
            if internal_stop.wait(poll):
                break
    except KeyboardInterrupt:
        if not quiet:
            print()
            ui.info("local-runner 已安全停止。")
    finally:
        internal_stop.set()
        p = bridge_proc_holder[0]
        if p is not None and p.poll() is None:
            try:
                p.terminate()
            except OSError:
                pass
        if bridge_thread is not None:
            bridge_thread.join(timeout=3.0)
        if can_sigterm and prev_sigterm is not None:
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except (ValueError, OSError):
                pass
    return 0
