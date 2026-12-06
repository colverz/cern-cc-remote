#!/usr/bin/env python3
"""
工作站端独立单文件工具: pc-run (CLI + 原生 stdio MCP Server)

设计约束:
  - 100% 独立、仅依赖 Python 3 标准库，严禁 import cern_claude.*，
    以便 `cern-claude deploy` 直接 scp 到远端 ~/.local/bin/pc-run 运行。
  - CLI 模式:
      pc-run --ping
      pc-run pytest tests/test_fit.py -v --tb=short
  - 原生 MCP Server 模式 (供 Claude Code 直接调用结构化工具 run_on_pc / ping_pc):
      pc-run --mcp [--root <项目目录>]
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


VERSION = "0.3.1"
DEFAULT_TIMEOUT_SEC = 300.0
POLL_INTERVAL_SEC = 0.15


def print_usage() -> None:
    print(
        "用法:\n"
        "  pc-run [--ping] [--timeout <秒>] [--root <目录>] [--] <命令> [参数...]\n"
        "  pc-run --mcp [--root <目录>]\n"
        "\n"
        "选项:\n"
        "  --ping             测试与本地 PC local-runner 的连通性与往返延迟\n"
        "  --mcp              以标准 stdio JSON-RPC 2.0 MCP Server 模式运行\n"
        "  --timeout <秒>     等待本地 PC 执行完成的最大秒数 (默认: 300)\n"
        "  --root <目录>      显式指定同步项目根目录 (默认向上查找)\n"
        "  -h, --help         显示本帮助信息\n",
        file=sys.stderr,
    )


def parse_args(argv: List[str]) -> Tuple[bool, bool, float, Optional[Path], List[str]]:
    """仅解析前导属于 pc-run 自身的选项，将目标命令与所有参数原样透传。"""
    ping = False
    mcp = False
    timeout = DEFAULT_TIMEOUT_SEC
    explicit_root: Optional[Path] = None

    i = 0
    n = len(argv)
    while i < n:
        tok = argv[i]
        if tok == "--":
            i += 1
            break
        if tok in ("-h", "--help"):
            print_usage()
            sys.exit(0)
        if tok == "--ping":
            ping = True
            i += 1
            continue
        if tok == "--mcp":
            mcp = True
            i += 1
            continue
        if tok == "--timeout":
            if i + 1 >= n:
                raise ValueError("--timeout 需要提供数值参数")
            timeout = float(argv[i + 1])
            i += 2
            continue
        if tok.startswith("--timeout="):
            timeout = float(tok.split("=", 1)[1])
            i += 1
            continue
        if tok == "--root":
            if i + 1 >= n:
                raise ValueError("--root 需要提供目录路径")
            explicit_root = Path(argv[i + 1])
            i += 2
            continue
        if tok.startswith("--root="):
            explicit_root = Path(tok.split("=", 1)[1])
            i += 1
            continue
        break

    cmd_argv = argv[i:]
    if not ping and not mcp and not cmd_argv:
        raise ValueError("缺少要执行的命令。示例: pc-run pytest tests/ 或 pc-run --ping")
    if timeout <= 0:
        raise ValueError("--timeout 必须大于 0")
    return ping, mcp, timeout, explicit_root, cmd_argv


def find_project_root(start_dir: Path, explicit_root: Optional[Path]) -> Path:
    if explicit_root is not None:
        return explicit_root.resolve()

    markers = (".cern-claude.json", ".claude-run", "mutagen.yml", "CLAUDE.md", ".git")
    cur = start_dir.resolve()
    for candidate in (cur, *cur.parents):
        for m in markers:
            if (candidate / m).exists():
                return candidate
    return cur


def atomic_write_json(target: Path, payload: Dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f"{target.name}.tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, target)


def read_result_safely(res_path: Path) -> Optional[Dict[str, Any]]:
    try:
        raw = res_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def dispatch_request(
    root: Path,
    req_type: str,
    cmd_argv: List[str],
    rel_cwd: str,
    timeout: float,
) -> Tuple[Optional[Dict[str, Any]], float]:
    req_id = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
    queue_dir = root / ".claude-run"
    req_path = queue_dir / "requests" / f"{req_id}.json"
    res_path = queue_dir / "results" / f"{req_id}.json"

    payload = {
        "id": req_id,
        "type": req_type,
        "argv": cmd_argv,
        "cwd": rel_cwd,
        "timeout_sec": timeout,
        "created_at": time.time(),
    }

    t0 = time.monotonic()
    atomic_write_json(req_path, payload)

    deadline = t0 + timeout
    result: Optional[Dict[str, Any]] = None
    while time.monotonic() < deadline:
        if res_path.exists():
            result = read_result_safely(res_path)
            if result is not None:
                break
        time.sleep(POLL_INTERVAL_SEC)

    elapsed = time.monotonic() - t0
    if result is None:
        try:
            req_path.unlink(missing_ok=True)
        except OSError:
            pass
        return None, elapsed

    for p in (req_path, res_path):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
    return result, elapsed


def _timeout_message(timeout: float) -> str:
    return (
        f"[pc-run] 等待本地 PC 响应超时 ({timeout:.0f}s)。\n"
        f"请确认:\n"
        f"  1. 本地 PC 已运行 `cern-claude up` 或 `cern-claude runner`\n"
        f"  2. Mutagen 同步处于正常状态: `mutagen sync list`"
    )


def run_cli_mode(
    ping: bool,
    timeout: float,
    explicit_root: Optional[Path],
    cmd_argv: List[str],
) -> int:
    cwd = Path.cwd().resolve()
    root = find_project_root(cwd, explicit_root)
    try:
        rel_cwd = cwd.relative_to(root).as_posix()
    except ValueError:
        print(f"[pc-run] 错误: 当前目录 {cwd} 不在项目根目录 {root} 之内。", file=sys.stderr)
        return 2

    result, elapsed = dispatch_request(
        root=root,
        req_type="ping" if ping else "exec",
        cmd_argv=cmd_argv,
        rel_cwd=rel_cwd,
        timeout=timeout,
    )
    if result is None:
        print(_timeout_message(timeout), file=sys.stderr)
        return 124

    if ping:
        info = result.get("info", {})
        print(
            f"PONG from local-runner ({elapsed * 1000:.0f} ms) | "
            f"OS={info.get('os', 'unknown')} | "
            f"Python={info.get('python', 'unknown')} | "
            f"Allowlist={','.join(info.get('allowlist', []))}"
        )
        return int(result.get("exit_code", 0))

    stdout_text = result.get("stdout", "")
    stderr_text = result.get("stderr", "")
    if stdout_text:
        sys.stdout.write(stdout_text)
        if not stdout_text.endswith("\n"):
            sys.stdout.write("\n")
        sys.stdout.flush()
    if stderr_text:
        sys.stderr.write(stderr_text)
        if not stderr_text.endswith("\n"):
            sys.stderr.write("\n")
        sys.stderr.flush()
    return int(result.get("exit_code", 1))


# ------------------------------------------------------------------------------
# 原生 stdio MCP Server 模式 (JSON-RPC 2.0 over newline-delimited stdio)
# ------------------------------------------------------------------------------

MCP_TOOLS = [
    {
        "name": "ping_pc",
        "description": "Check connectivity, round-trip latency, OS, Python path, and allowed commands of the external execution runner.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "timeout_sec": {
                    "type": "number",
                    "description": "Max seconds to wait for runner response (default 15).",
                }
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "run_on_pc",
        "description": "Run a whitelisted build, test, or Python command on the external runner host (using its CPU/GPU and environment) and return stdout, stderr, and exit code.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Whitelisted bare command name (e.g. pytest, python, python3, make, cmake, cargo, ruff, mypy, npm, node).",
                },
                "args": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Arguments passed to the command.",
                },
                "cwd": {
                    "type": "string",
                    "description": "Optional relative subdirectory inside the project root (default '.').",
                },
                "timeout_sec": {
                    "type": "number",
                    "description": "Timeout in seconds (default 300).",
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    },
]


def _mcp_send(payload: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _mcp_error(req_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _mcp_tool_text(text: str, is_error: bool = False) -> Dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _handle_mcp_call(root: Path, params: Dict[str, Any]) -> Dict[str, Any]:
    name = params.get("name")
    arguments = params.get("arguments") or {}
    if not isinstance(arguments, dict):
        return _mcp_tool_text("Invalid tool arguments: expected JSON object.", is_error=True)

    if name == "ping_pc":
        timeout = float(arguments.get("timeout_sec", 15.0))
        result, elapsed = dispatch_request(root, "ping", [], ".", timeout)
        if result is None:
            return _mcp_tool_text(_timeout_message(timeout), is_error=True)
        info = result.get("info", {})
        msg = (
            f"PONG from local-runner ({elapsed * 1000:.0f} ms)\n"
            f"OS: {info.get('os', 'unknown')}\n"
            f"Python: {info.get('python', 'unknown')}\n"
            f"Allowlist: {', '.join(info.get('allowlist', []))}"
        )
        return _mcp_tool_text(msg, is_error=int(result.get("exit_code", 0)) != 0)

    if name == "run_on_pc":
        command = arguments.get("command")
        if not isinstance(command, str) or not command.strip():
            return _mcp_tool_text("Parameter 'command' must be a non-empty string.", is_error=True)

        raw_args = arguments.get("args", [])
        if not isinstance(raw_args, list) or not all(isinstance(x, str) for x in raw_args):
            return _mcp_tool_text("Parameter 'args' must be an array of strings.", is_error=True)

        rel_cwd = str(arguments.get("cwd") or ".")
        target_cwd = (root / rel_cwd).resolve()
        try:
            rel_posix = target_cwd.relative_to(root.resolve()).as_posix()
        except ValueError:
            return _mcp_tool_text(f"Invalid cwd outside project root: {rel_cwd}", is_error=True)

        timeout = float(arguments.get("timeout_sec", DEFAULT_TIMEOUT_SEC))
        result, elapsed = dispatch_request(
            root=root,
            req_type="exec",
            cmd_argv=[command.strip(), *raw_args],
            rel_cwd=rel_posix,
            timeout=timeout,
        )
        if result is None:
            return _mcp_tool_text(_timeout_message(timeout), is_error=True)

        exit_code = int(result.get("exit_code", 1))
        duration = result.get("duration_sec", round(elapsed, 3))
        stdout_text = result.get("stdout", "")
        stderr_text = result.get("stderr", "")

        parts = [f"Exit code: {exit_code} | Duration: {duration}s"]
        if stdout_text:
            parts.append(f"--- STDOUT ---\n{stdout_text.rstrip()}")
        if stderr_text:
            parts.append(f"--- STDERR ---\n{stderr_text.rstrip()}")
        return _mcp_tool_text("\n".join(parts), is_error=(exit_code != 0))

    return _mcp_tool_text(f"Unknown tool: {name}", is_error=True)


def run_mcp_mode(explicit_root: Optional[Path]) -> int:
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        raw = line.strip()
        if not raw:
            continue

        try:
            msg = json.loads(raw)
        except json.JSONDecodeError as exc:
            _mcp_send(_mcp_error(None, -32700, f"Parse error: {exc}"))
            continue

        if not isinstance(msg, dict):
            _mcp_send(_mcp_error(None, -32600, "Invalid Request"))
            continue

        req_id = msg.get("id")
        method = msg.get("method", "")
        params = msg.get("params") or {}

        # JSON-RPC 2.0 规定：无 id 的通知不得回写响应
        if req_id is None:
            continue

        if method == "initialize":
            proto_ver = params.get("protocolVersion", "2024-11-05") if isinstance(params, dict) else "2024-11-05"
            _mcp_send(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": proto_ver,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "pc-run", "version": VERSION},
                    },
                }
            )
        elif method == "ping":
            _mcp_send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "tools/list":
            _mcp_send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}})
        elif method == "tools/call":
            # 每次调用时动态定位当前项目根目录，兼容单实例与目录切换
            root = find_project_root(Path.cwd().resolve(), explicit_root)
            res = _handle_mcp_call(root, params if isinstance(params, dict) else {})
            _mcp_send({"jsonrpc": "2.0", "id": req_id, "result": res})
        else:
            _mcp_send(_mcp_error(req_id, -32601, f"Method not found: {method}"))

    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    try:
        ping, mcp, timeout, explicit_root, cmd_argv = parse_args(sys.argv[1:])
    except ValueError as exc:
        print(f"[pc-run] 参数错误: {exc}", file=sys.stderr)
        return 2

    if mcp:
        return run_mcp_mode(explicit_root)
    return run_cli_mode(ping, timeout, explicit_root, cmd_argv)


if __name__ == "__main__":
    sys.exit(main())
