#!/usr/bin/env python3
"""
工作站端独立单文件工具: pc-run (CLI + 原生 stdio MCP Server + SSH Socket Bridge)

设计约束:
  - 100% 独立、仅依赖 Python 3 标准库，严禁 import cern_claude.*，
    以便 `cern-claude setup` / `deploy` 直接 scp 到远端 ~/.local/bin/pc-run 运行。
  - CLI 模式:
      pc-run --ping
      pc-run pytest tests/test_fit.py -v --tb=short
  - 原生 MCP Server 模式 (供 Claude Code 直接调用结构化工具 run_on_pc / ping_pc):
      pc-run --mcp [--root <项目目录>]
  - SSH Stdio <-> Unix Socket Bridge 模式 (由本地 PC 通过 ssh 长连接拉起):
      pc-run --bridge [--root <项目目录>]
"""

from __future__ import annotations

import hashlib
import json
import os
import queue
import socket
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


VERSION = "0.4.0"
DEFAULT_TIMEOUT_SEC = 300.0
POLL_INTERVAL_SEC = 0.15


def print_usage() -> None:
    print(
        "用法:\n"
        "  pc-run [--ping] [--timeout <秒>] [--root <目录>] [--] <命令> [参数...]\n"
        "  pc-run --mcp [--root <目录>]\n"
        "  pc-run --bridge [--root <目录>]\n"
        "\n"
        "选项:\n"
        "  --ping             测试与本地 PC local-runner 的连通性与往返延迟\n"
        "  --mcp              以标准 stdio JSON-RPC 2.0 MCP Server 模式运行\n"
        "  --bridge           以 SSH Stdio <-> 0600 Unix Socket 桥接模式运行\n"
        "  --timeout <秒>     等待本地 PC 执行完成的最大秒数 (默认: 300)\n"
        "  --root <目录>      显式指定同步项目根目录 (默认向上查找)\n"
        "  -V, --version      显示 pc-run 版本号\n"
        "  -h, --help         显示本帮助信息\n",
        file=sys.stderr,
    )


def parse_args(argv: List[str]) -> Tuple[str, float, Optional[Path], List[str]]:
    """仅解析前导属于 pc-run 自身的选项，将目标命令与所有参数原样透传。

    返回 `(mode, timeout, explicit_root, cmd_argv)`，其中 `mode` 为
    `"ping"` / `"mcp"` / `"bridge"` / `"exec"` 之一。
    """
    ping = False
    mcp = False
    bridge = False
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
        if tok in ("-V", "--version"):
            print(f"pc-run {VERSION}")
            sys.exit(0)
        if tok == "--ping":
            ping = True
            i += 1
            continue
        if tok == "--mcp":
            mcp = True
            i += 1
            continue
        if tok == "--bridge":
            bridge = True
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

    if sum((int(ping), int(mcp), int(bridge))) > 1:
        raise ValueError("--ping、--mcp 与 --bridge 不能同时使用")

    cmd_argv = argv[i:]
    if bridge:
        mode = "bridge"
    elif mcp:
        mode = "mcp"
    elif ping:
        mode = "ping"
    else:
        mode = "exec"

    if mode == "exec" and not cmd_argv:
        raise ValueError("缺少要执行的命令。示例: pc-run pytest tests/ 或 pc-run --ping")
    if timeout <= 0:
        raise ValueError("--timeout 必须大于 0")
    return mode, timeout, explicit_root, cmd_argv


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


def bridge_socket_path(root: Path) -> Path:
    """返回当前项目根目录对应的本地 Unix Domain Socket 路径 (~/.cache/cern-claude/bridge-<hash>.sock)。"""
    digest = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:12]
    return Path.home() / ".cache" / "cern-claude" / f"bridge-{digest}.sock"


def _recv_line_from_socket(conn: socket.socket, max_bytes: int = 8 * 1024 * 1024) -> Optional[str]:
    chunks: List[bytes] = []
    total = 0
    while True:
        chunk = conn.recv(65536)
        if not chunk:
            break
        nl = chunk.find(b"\n")
        if nl != -1:
            chunks.append(chunk[:nl])
            return b"".join(chunks).decode("utf-8", errors="replace")
        chunks.append(chunk)
        total += len(chunk)
        if total > max_bytes:
            raise ValueError("Socket line exceeds max length")
    if not chunks:
        return None
    return b"".join(chunks).decode("utf-8", errors="replace")


def _dispatch_via_bridge(
    sock_path: Path,
    payload: Dict[str, Any],
    timeout: float,
) -> Optional[Dict[str, Any]]:
    """优先通过本机 0600 Unix Socket -> SSH 长连接直达本地 PC；失败返回 None 触发文件队列回退。"""
    if not hasattr(socket, "AF_UNIX") or not sock_path.exists():
        return None

    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    except OSError:
        return None

    try:
        sock.settimeout(max(5.0, float(timeout) + 15.0))
        sock.connect(str(sock_path))
        raw = json.dumps(payload, ensure_ascii=False) + "\n"
        sock.sendall(raw.encode("utf-8"))
        line = _recv_line_from_socket(sock)
        if not line:
            return None
        data = json.loads(line)
        if isinstance(data, dict):
            data.setdefault("_transport", "ssh-bridge")
            return data
        return None
    except (OSError, json.JSONDecodeError, ValueError):
        return None
    finally:
        try:
            sock.close()
        except OSError:
            pass


def dispatch_request(
    root: Path,
    req_type: str,
    cmd_argv: List[str],
    rel_cwd: str,
    timeout: float,
) -> Tuple[Optional[Dict[str, Any]], float]:
    req_id = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
    payload = {
        "id": req_id,
        "type": req_type,
        "argv": cmd_argv,
        "cwd": rel_cwd,
        "timeout_sec": timeout,
        "created_at": time.time(),
    }

    t0 = time.monotonic()

    # 1. 快速路径: 通过出站 SSH Socket Bridge (< 200ms)
    bridge_res = _dispatch_via_bridge(bridge_socket_path(root), payload, timeout)
    if bridge_res is not None:
        return bridge_res, time.monotonic() - t0

    # 2. 兼容回退: 通过 .claude-run/ 文件队列 (Mutagen 同步)
    queue_dir = root / ".claude-run"
    req_path = queue_dir / "requests" / f"{req_id}.json"
    res_path = queue_dir / "results" / f"{req_id}.json"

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
    result.setdefault("_transport", "file-queue")
    return result, elapsed


def _timeout_message(timeout: float) -> str:
    return (
        f"[pc-run] 等待本地 PC 响应超时 ({timeout:.0f}s)。\n"
        f"请确认:\n"
        f"  1. 本地 PC 已运行 `cern-claude open` 或 `cern-claude runner`\n"
        f"  2. SSH Bridge 或 Mutagen 同步处于正常状态: `cern-claude status`"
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
        transport = result.get("_transport", "unknown")
        print(
            f"PONG from local-runner ({elapsed * 1000:.0f} ms) | "
            f"Transport={transport} | "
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


def run_bridge_mode(explicit_root: Optional[Path]) -> int:
    """工作站侧常驻桥接模式:
    监听私有 0600 Unix Domain Socket，将单行 JSON 请求转发到 stdout（由本地 PC SSH 拉起），
    再将 stdin 收到的本地 PC 执行结果原样写回 Socket。
    """
    if not hasattr(socket, "AF_UNIX"):
        print("[pc-run] 错误: 当前平台不支持 AF_UNIX Unix Domain Socket。", file=sys.stderr)
        return 1

    root = find_project_root(Path.cwd().resolve(), explicit_root)
    sock_path = bridge_socket_path(root)
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(sock_path.parent, 0o700)
    except OSError:
        pass
    try:
        sock_path.unlink(missing_ok=True)
    except OSError:
        pass

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        srv.bind(str(sock_path))
        try:
            os.chmod(sock_path, 0o600)
        except OSError:
            pass
        srv.listen(8)
        srv.settimeout(0.2)

        stop_event = threading.Event()
        resp_queue: "queue.Queue[Optional[str]]" = queue.Queue()

        def _stdin_reader() -> None:
            try:
                while not stop_event.is_set():
                    line = sys.stdin.readline()
                    if not line:
                        break
                    stripped = line.strip()
                    if stripped:
                        resp_queue.put(stripped)
            except (OSError, ValueError):
                pass
            finally:
                stop_event.set()
                resp_queue.put(None)

        reader = threading.Thread(target=_stdin_reader, daemon=True)
        reader.start()

        sys.stdout.write(
            json.dumps(
                {
                    "type": "bridge_ready",
                    "socket": str(sock_path),
                    "root": str(root),
                    "version": VERSION,
                },
                ensure_ascii=False,
            )
            + "\n"
        )
        sys.stdout.flush()

        while not stop_event.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break

            with conn:
                conn.settimeout(5.0)
                try:
                    req_line = _recv_line_from_socket(conn)
                except (OSError, ValueError):
                    continue
                if not req_line:
                    continue

                try:
                    req_obj = json.loads(req_line)
                    if not isinstance(req_obj, dict):
                        raise ValueError("Request must be a JSON object")
                except (json.JSONDecodeError, ValueError) as exc:
                    err = json.dumps({"exit_code": 2, "stderr": f"Invalid bridge request: {exc}"})
                    try:
                        conn.sendall((err + "\n").encode("utf-8"))
                    except OSError:
                        pass
                    continue

                req_timeout = float(req_obj.get("timeout_sec", DEFAULT_TIMEOUT_SEC) or DEFAULT_TIMEOUT_SEC)
                try:
                    sys.stdout.write(json.dumps(req_obj, ensure_ascii=False) + "\n")
                    sys.stdout.flush()
                except OSError:
                    stop_event.set()
                    break

                deadline = time.monotonic() + max(15.0, req_timeout + 20.0)
                resp_line: Optional[str] = None
                timed_out = False
                while not stop_event.is_set():
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        timed_out = True
                        break
                    try:
                        item = resp_queue.get(timeout=min(0.2, rem))
                    except queue.Empty:
                        continue
                    if item is None:
                        break
                    resp_line = item
                    break

                if resp_line is None:
                    if timed_out:
                        err = json.dumps(
                            {
                                "id": req_obj.get("id", ""),
                                "exit_code": 124,
                                "stdout": "",
                                "stderr": _timeout_message(req_timeout),
                            },
                            ensure_ascii=False,
                        )
                        try:
                            conn.sendall((err + "\n").encode("utf-8"))
                        except OSError:
                            pass
                    break

                try:
                    conn.sendall((resp_line.rstrip("\r\n") + "\n").encode("utf-8"))
                except OSError:
                    pass
    finally:
        try:
            srv.close()
        except OSError:
            pass
        try:
            sock_path.unlink(missing_ok=True)
        except OSError:
            pass
    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    try:
        mode, timeout, explicit_root, cmd_argv = parse_args(sys.argv[1:])
    except ValueError as exc:
        print(f"[pc-run] 参数错误: {exc}", file=sys.stderr)
        return 2

    if mode == "bridge":
        return run_bridge_mode(explicit_root)
    if mode == "mcp":
        return run_mcp_mode(explicit_root)
    return run_cli_mode(mode == "ping", timeout, explicit_root, cmd_argv)


if __name__ == "__main__":
    sys.exit(main())
