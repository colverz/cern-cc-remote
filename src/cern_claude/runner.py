"""本地 PC 端白名单执行守护进程。"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Optional, Set, Tuple

from cern_claude import ui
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


def handle_request(
    req_path: Path,
    results_dir: Path,
    root: Path,
    python_exe: str,
    allowlist: Set[str],
    allow_all: bool,
    confirm: bool,
    max_timeout: float,
    max_age: float,
    quiet: bool = False,
) -> None:
    req = read_json_safely(req_path)
    if req is None:
        return

    req_id = str(req.get("id") or req_path.stem)
    res_path = results_dir / f"{req_id}.json"
    req_type = req.get("type", "exec")
    created_at = float(req.get("created_at", time.time()))
    age = time.time() - created_at

    if age > max_age:
        atomic_write_json(
            res_path,
            {
                "id": req_id,
                "exit_code": 125,
                "stdout": "",
                "stderr": f"[local-runner] Request expired (age={age:.1f}s > max_age={max_age:.1f}s).",
                "duration_sec": 0.0,
                "truncated": False,
            },
        )
        return

    if req_type == "ping":
        atomic_write_json(
            res_path,
            {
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
            },
        )
        if not quiet:
            ui.ok(f"{_timestamp()} PING <- {req_id}")
        return

    argv = req.get("argv") or []
    rel_cwd = str(req.get("cwd") or ".")
    req_timeout = min(float(req.get("timeout_sec", 300.0)), max_timeout)

    target_cwd = (root / rel_cwd).resolve()
    if not is_within_root(root, target_cwd) or not target_cwd.is_dir():
        atomic_write_json(
            res_path,
            {
                "id": req_id,
                "exit_code": 2,
                "stdout": "",
                "stderr": f"[local-runner] Invalid cwd outside project root or missing: {rel_cwd}",
                "duration_sec": 0.0,
                "truncated": False,
            },
        )
        return

    resolved_argv, err_msg = resolve_command(argv, python_exe, allowlist, allow_all)
    if err_msg or resolved_argv is None:
        if not quiet:
            ui.warn(f"{_timestamp()} BLOCKED ({req_id}): {' '.join(argv)} -> {err_msg}")
        atomic_write_json(
            res_path,
            {
                "id": req_id,
                "exit_code": 126,
                "stdout": "",
                "stderr": f"[local-runner] {err_msg}",
                "duration_sec": 0.0,
                "truncated": False,
            },
        )
        return

    cmd_display = " ".join(argv)
    if not quiet:
        ui.step("EXEC", f"{_timestamp()} cwd={rel_cwd} :: {cmd_display}")

    if confirm:
        try:
            ans = input("[local-runner] Allow execution on local PC? [y/N]: ").strip().lower()
        except EOFError:
            ans = "n"
        if ans not in ("y", "yes"):
            atomic_write_json(
                res_path,
                {
                    "id": req_id,
                    "exit_code": 126,
                    "stdout": "",
                    "stderr": "[local-runner] Rejected by local user confirmation.",
                    "duration_sec": 0.0,
                    "truncated": False,
                },
            )
            if not quiet:
                ui.warn("Rejected by local user.")
            return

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

    atomic_write_json(
        res_path,
        {
            "id": req_id,
            "exit_code": exit_code,
            "stdout": out_trunc,
            "stderr": err_trunc,
            "duration_sec": round(duration, 3),
            "truncated": t1 or t2,
        },
    )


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

    processed: Set[str] = set()
    now = time.time()
    for existing in sorted(requests_dir.glob("*.json")):
        req = read_json_safely(existing)
        if req is None:
            continue
        if now - float(req.get("created_at", 0.0)) > max_age:
            processed.add(existing.stem)

    if not quiet:
        ui.info(f"监听项目目录: {root}")
        ui.info(f"本地 Python:  {python_exe}")
        ui.info(f"白名单命令:   {'*ALL*' if allow_all else ', '.join(sorted(allowlist))}")
        ui.info(f"手动确认模式: {'ON' if confirm else 'OFF'} | 按 Ctrl+C 停止")

    try:
        while stop_event is None or not stop_event.is_set():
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
                    max_age=max_age,
                    quiet=quiet,
                )
            if stop_event is not None:
                if stop_event.wait(poll):
                    break
            else:
                time.sleep(poll)
    except KeyboardInterrupt:
        if not quiet:
            print()
            ui.info("local-runner 已安全停止。")
    return 0
