"""cern-claude 全自动端到端集成测试套件（零第三方依赖 stdlib unittest）。"""

from __future__ import annotations

import ast
import io
import json
import os
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from typing import Any, Dict

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from cern_claude import __version__, cli  # noqa: E402
from cern_claude.config import load_project_config, scaffold_project, switch_host  # noqa: E402
from cern_claude.mutagen_mgr import (  # noqa: E402
    detect_platform_asset,
    find_mutagen,
    install_mutagen,
    quote_remote_path,
)
from cern_claude.protocol import DEFAULT_ALLOWLIST, atomic_write_json, queue_paths, read_json_safely  # noqa: E402
from cern_claude.remote import build_open_tmux_command, render_ssh_config_snippet  # noqa: E402
from cern_claude.runner import execute_request_dict, run_daemon  # noqa: E402


REMOTE_CLI_PATH = SRC_DIR / "cern_claude" / "remote_cli.py"


class TestScaffoldingAndSwitch(unittest.TestCase):
    def test_init_idempotency_and_switch(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cern-init-") as tmpdir:
            root = Path(tmpdir) / "my_physics_proj"
            root.mkdir()

            # 用户已有的 CLAUDE.md 内容必须被完整保留
            (root / "CLAUDE.md").write_text("# My Custom Rules\nKeep this line.\n", encoding="utf-8")
            (root / ".gitignore").write_text("*.log\n.claude-run/\n", encoding="utf-8")

            scaffold_project(root, host="test-ws")
            # 再次运行验证幂等性
            scaffold_project(root, host="test-ws")

            cfg = load_project_config(root)
            self.assertEqual(cfg["host"], "test-ws")
            self.assertEqual(cfg["remote_dir"], "~/synced/my_physics_proj")

            claude_md = (root / "CLAUDE.md").read_text(encoding="utf-8")
            self.assertIn("# My Custom Rules", claude_md)
            self.assertIn("Keep this line.", claude_md)
            self.assertEqual(claude_md.count("<!-- cern-claude:start -->"), 1)

            gi_lines = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
            self.assertEqual(gi_lines.count(".claude-run/"), 1)
            self.assertEqual(gi_lines.count(".cern-claude.json"), 1)
            self.assertEqual(gi_lines.count("mutagen.yml"), 1)
            self.assertEqual(gi_lines.count("mutagen.yml.lock"), 1)

            mutagen_text = (root / "mutagen.yml").read_text(encoding="utf-8")
            self.assertIn('beta: "test-ws:~/synced/my_physics_proj"', mutagen_text)
            self.assertIn('- "/mutagen.yml"', mutagen_text)
            self.assertIn('- "/mutagen.yml.lock"', mutagen_text)
            self.assertIn('- "/.cern-claude.json"', mutagen_text)

            # 若安装有 PyYAML，校验生成的 mutagen.yml 为合法 YAML
            try:
                import yaml  # type: ignore

                parsed = yaml.safe_load(mutagen_text)
                self.assertIn("sync", parsed)
            except ImportError:
                pass

            # 测试 switch 一键迁移至 cern-ws
            switch_host(root, "cern-ws")
            cfg2 = load_project_config(root)
            self.assertEqual(cfg2["host"], "cern-ws")
            mutagen_text2 = (root / "mutagen.yml").read_text(encoding="utf-8")
            self.assertIn('beta: "cern-ws:~/synced/my_physics_proj"', mutagen_text2)
            self.assertIn("- \"/.git\"", mutagen_text2)


class TestCliBridgeE2E(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(prefix="cern-cli-e2e-")
        self.root = Path(self._tmpdir.name).resolve()
        (self.root / "CLAUDE.md").write_text("# test\n", encoding="utf-8")
        self.subdir = self.root / "subdir"
        self.subdir.mkdir()

        self.stop_event = threading.Event()
        self.thread = threading.Thread(
            target=run_daemon,
            kwargs={
                "root": self.root,
                "poll": 0.05,
                "stop_event": self.stop_event,
                "quiet": True,
            },
            daemon=True,
        )
        self.thread.start()
        time.sleep(0.2)

    def tearDown(self) -> None:
        self.stop_event.set()
        self.thread.join(timeout=3.0)
        self._tmpdir.cleanup()

    def _run_remote(self, args: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(REMOTE_CLI_PATH), *args],
            cwd=str(cwd or self.root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )

    def test_standalone_remote_cli_has_no_package_imports(self) -> None:
        tree = ast.parse(REMOTE_CLI_PATH.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertFalse(alias.name.startswith("cern_claude"), f"Forbidden import: {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                self.assertFalse(mod.startswith("cern_claude"), f"Forbidden from-import: {mod}")
                self.assertEqual(node.level, 0, "Forbidden relative import in standalone remote_cli.py")

    def test_ping_exec_error_subdir_and_whitelist(self) -> None:
        r_ping = self._run_remote(["--ping", "--timeout", "10"])
        self.assertEqual(r_ping.returncode, 0, r_ping.stderr)
        self.assertIn("PONG from local-runner", r_ping.stdout)

        r_ok = self._run_remote(["python3", "-c", "print('hello-v2')"])
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        self.assertEqual(r_ok.stdout.strip(), "hello-v2")

        r_err = self._run_remote(["python", "-c", "import sys; sys.stderr.write('boom\\n'); sys.exit(2)"])
        self.assertEqual(r_err.returncode, 2)
        self.assertIn("boom", r_err.stderr)

        r_sub = self._run_remote(
            ["python", "-c", "import os; print(os.path.basename(os.getcwd()))"],
            cwd=self.subdir,
        )
        self.assertEqual(r_sub.returncode, 0, r_sub.stderr)
        self.assertEqual(r_sub.stdout.strip(), "subdir")

        r_blk = self._run_remote(["sudo", "ls", "/"])
        self.assertEqual(r_blk.returncode, 126)
        self.assertIn("blocked", r_blk.stderr)

        reqs = list((self.root / ".claude-run" / "requests").glob("*.json"))
        ress = list((self.root / ".claude-run" / "results").glob("*.json"))
        self.assertEqual(reqs, [])
        self.assertEqual(ress, [])


class TestMcpProtocolE2E(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory(prefix="cern-mcp-e2e-")
        self.root = Path(self._tmpdir.name).resolve()
        (self.root / "CLAUDE.md").write_text("# mcp test\n", encoding="utf-8")

        self.stop_event = threading.Event()
        self.thread = threading.Thread(
            target=run_daemon,
            kwargs={
                "root": self.root,
                "poll": 0.05,
                "stop_event": self.stop_event,
                "quiet": True,
            },
            daemon=True,
        )
        self.thread.start()
        time.sleep(0.2)

        self.mcp_proc = subprocess.Popen(
            [sys.executable, str(REMOTE_CLI_PATH), "--mcp", "--root", str(self.root)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

    def tearDown(self) -> None:
        for stream in (self.mcp_proc.stdin, self.mcp_proc.stdout, self.mcp_proc.stderr):
            if stream and not stream.closed:
                stream.close()
        try:
            self.mcp_proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.mcp_proc.kill()
            self.mcp_proc.wait(timeout=2)
        self.stop_event.set()
        self.thread.join(timeout=3.0)
        self._tmpdir.cleanup()

    def _rpc(self, payload: Dict[str, Any], expect_reply: bool = True) -> Dict[str, Any]:
        assert self.mcp_proc.stdin is not None and self.mcp_proc.stdout is not None
        self.mcp_proc.stdin.write(json.dumps(payload) + "\n")
        self.mcp_proc.stdin.flush()
        if not expect_reply:
            return {}
        line = self.mcp_proc.stdout.readline()
        self.assertTrue(line, "MCP server closed stdout unexpectedly")
        return json.loads(line)

    def test_mcp_stdio_lifecycle_and_tools(self) -> None:
        init_res = self._rpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            }
        )
        self.assertEqual(init_res["result"]["serverInfo"]["name"], "pc-run")
        self.assertEqual(init_res["result"]["serverInfo"]["version"], __version__)

        # Notification (no id) must not produce a response line
        self._rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, expect_reply=False)

        tools_res = self._rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tool_names = {t["name"] for t in tools_res["result"]["tools"]}
        self.assertEqual(tool_names, {"ping_pc", "run_on_pc"})

        ping_res = self._rpc(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "ping_pc", "arguments": {"timeout_sec": 10}},
            }
        )
        self.assertFalse(ping_res["result"]["isError"])
        self.assertIn("PONG from local-runner", ping_res["result"]["content"][0]["text"])

        exec_res = self._rpc(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "run_on_pc",
                    "arguments": {"command": "python", "args": ["-c", "print(6 * 7)"]},
                },
            }
        )
        self.assertFalse(exec_res["result"]["isError"])
        self.assertIn("42", exec_res["result"]["content"][0]["text"])

        blk_res = self._rpc(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "run_on_pc",
                    "arguments": {"command": "sudo", "args": ["id"]},
                },
            }
        )
        self.assertTrue(blk_res["result"]["isError"])
        self.assertIn("blocked", blk_res["result"]["content"][0]["text"])


class TestDoctorLocal(unittest.TestCase):
    def test_doctor_local_only_exit_zero(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cern-doc-") as tmpdir:
            root = Path(tmpdir)
            scaffold_project(root, host="test-ws")
            rc = cli.main(["doctor", "--local-only", "--root", str(root)])
            self.assertEqual(rc, 0)


class TestMutagenManager(unittest.TestCase):
    def test_detect_platform_asset(self) -> None:
        os_w, name_w, url_w = detect_platform_asset("win32", "AMD64", "v0.18.1")
        self.assertEqual(os_w, "windows")
        self.assertEqual(name_w, "mutagen_windows_amd64_v0.18.1.zip")
        self.assertIn("releases/download/v0.18.1/mutagen_windows_amd64_v0.18.1.zip", url_w)

        os_l, name_l, _ = detect_platform_asset("linux", "x86_64", "v0.18.1")
        self.assertEqual(os_l, "linux")
        self.assertEqual(name_l, "mutagen_linux_amd64_v0.18.1.tar.gz")

        os_m, name_m, url_m = detect_platform_asset("darwin", "arm64", "v0.18.1", mirror="https://mirror.example.com/")
        self.assertEqual(os_m, "darwin")
        self.assertEqual(name_m, "mutagen_darwin_arm64_v0.18.1.tar.gz")
        self.assertTrue(url_m.startswith("https://mirror.example.com/https://github.com/"))

    def test_install_from_zip_and_tar_and_reject_traversal(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cern-mutagen-") as tmpdir:
            base = Path(tmpdir)

            # 1. 合法 .zip (Windows 形态)
            good_zip = base / "mutagen_win.zip"
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("mutagen.exe", b"fake-win-exe")
                zf.writestr("mutagen-agents.tar.gz", b"fake-agents-bundle")

            win_target = base / "bin_win"
            installed_win = install_mutagen(from_archive=good_zip, target_dir=win_target, verify_exec=False)
            self.assertTrue(installed_win.is_file())
            self.assertTrue((win_target / "mutagen-agents.tar.gz").is_file())
            if os.name == "nt":
                found_bin, found_src = find_mutagen(managed_dir=win_target)
                self.assertEqual(found_src, "managed")
                self.assertEqual(Path(found_bin), installed_win)

            # 2. 合法 .tar.gz (Linux/macOS 形态)
            good_tar = base / "mutagen_nix.tar.gz"
            with tarfile.open(good_tar, "w:gz") as tf:
                for fname, data in (("mutagen", b"#!/bin/sh\necho ok\n"), ("mutagen-agents.tar.gz", b"agents")):
                    ti = tarfile.TarInfo(fname)
                    ti.size = len(data)
                    tf.addfile(ti, io.BytesIO(data))

            nix_target = base / "bin_nix"
            installed_nix = install_mutagen(from_archive=good_tar, target_dir=nix_target, verify_exec=False)
            self.assertTrue(installed_nix.is_file())
            self.assertTrue((nix_target / "mutagen-agents.tar.gz").is_file())

            # 3. 恶意路径穿越 .zip 与 .tar.gz 必须被拒绝
            bad_zip = base / "evil.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../evil.txt", b"pwn")
                zf.writestr("mutagen.exe", b"x")
                zf.writestr("mutagen-agents.tar.gz", b"y")
            with self.assertRaises(ValueError):
                install_mutagen(from_archive=bad_zip, target_dir=base / "bad_out_zip", verify_exec=False)

            bad_tar = base / "evil.tar.gz"
            with tarfile.open(bad_tar, "w:gz") as tf:
                data = b"pwn"
                ti = tarfile.TarInfo("../evil.txt")
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
            with self.assertRaises(ValueError):
                install_mutagen(from_archive=bad_tar, target_dir=base / "bad_out_tar", verify_exec=False)


class TestNativeCcOpenCommand(unittest.TestCase):
    def test_build_open_tmux_command_and_tilde_quote(self) -> None:
        self.assertEqual(quote_remote_path("~/synced/my proj"), "~/'synced/my proj'")
        self.assertEqual(quote_remote_path("/opt/work dir"), "'/opt/work dir'")

        cmd = build_open_tmux_command(
            remote_dir="~/synced/proj",
            project_name="proj",
            continue_last=True,
        )
        self.assertIn("tmux has-session -t claude-proj", cmd)
        self.assertIn("tmux attach -t claude-proj", cmd)
        self.assertIn("tmux new-session -s claude-proj", cmd)
        self.assertIn("$HOME/.local/bin", cmd)
        self.assertIn("claude --continue", cmd)

        shell_cmd = build_open_tmux_command(
            remote_dir="~/synced/proj",
            project_name="proj",
            launch_claude=False,
        )
        self.assertIn("tmux new -As claude-proj", shell_cmd)
        self.assertNotIn("claude --continue", shell_cmd)

    def test_v04_cli_parsers_and_ssh_config(self) -> None:
        parser = cli.build_parser()
        ns_setup = parser.parse_args(["setup", "--host", "cern-ws", "--skip-mutagen"])
        self.assertEqual(ns_setup.command, "setup")
        self.assertEqual(ns_setup.host, "cern-ws")
        self.assertTrue(ns_setup.register_mcp)

        ns_open = parser.parse_args(["open", "--host", "cern-ws", "--shell", "--no-bridge", "--", "--model", "sonnet"])
        self.assertEqual(ns_open.host, "cern-ws")
        self.assertTrue(ns_open.shell)
        self.assertTrue(ns_open.no_bridge)
        self.assertEqual(ns_open.claude_args, ["--", "--model", "sonnet"])

        ns_status = parser.parse_args(["status", "--host", "cern-ws", "--deep"])
        self.assertEqual(ns_status.host, "cern-ws")
        self.assertTrue(ns_status.deep)

        ns_switch = parser.parse_args(["switch", "cern-ws", "--deploy"])
        self.assertEqual(ns_switch.host, "cern-ws")
        self.assertTrue(ns_switch.deploy)

        cern_snip = render_ssh_config_snippet("cern")
        test_snip = render_ssh_config_snippet("test")
        self.assertIn("lxtunnel.cern.ch", cern_snip)
        self.assertIn("ProxyJump cern-bastion", cern_snip)
        self.assertIn("Host test-ws", test_snip)

    def test_remote_cli_version_matches_package(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(REMOTE_CLI_PATH), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertEqual(proc.stdout.strip(), f"pc-run {__version__}")

    def test_execute_request_dict_and_pre_exec_hook(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cern-hook-") as tmpdir:
            root = Path(tmpdir).resolve()
            hook_calls = []

            ping_res = execute_request_dict(
                req={"id": "p1", "type": "ping"},
                root=root,
                python_exe=sys.executable,
                allowlist=set(DEFAULT_ALLOWLIST),
                allow_all=False,
                confirm=False,
                max_timeout=30.0,
                quiet=True,
                pre_exec_hook=lambda: hook_calls.append("called"),
            )
            self.assertEqual(ping_res["exit_code"], 0)
            self.assertEqual(hook_calls, [])

            exec_res = execute_request_dict(
                req={
                    "id": "e1",
                    "type": "exec",
                    "argv": ["python", "-c", "print('HOOK_OK')"],
                    "cwd": ".",
                    "timeout_sec": 10.0,
                },
                root=root,
                python_exe=sys.executable,
                allowlist=set(DEFAULT_ALLOWLIST),
                allow_all=False,
                confirm=False,
                max_timeout=30.0,
                quiet=True,
                pre_exec_hook=lambda: hook_calls.append("called"),
            )
            self.assertEqual(exec_res["exit_code"], 0)
            self.assertIn("HOOK_OK", exec_res["stdout"])
            self.assertEqual(hook_calls, ["called"])

    @unittest.skipUnless(hasattr(socket, "AF_UNIX"), "Platform does not support AF_UNIX sockets")
    def test_unix_socket_bridge_e2e(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cbr-") as tmpdir:
            base = Path(tmpdir).resolve()
            root = base / "proj"
            fake_home = base / "h"
            root.mkdir()
            fake_home.mkdir()
            (root / ".cern-claude.json").write_text('{"host":"test-ws"}\n', encoding="utf-8")

            env = {
                **os.environ,
                "HOME": str(fake_home),
                "USERPROFILE": str(fake_home),
                "PYTHONIOENCODING": "utf-8",
            }

            bridge_proc = subprocess.Popen(
                [sys.executable, str(REMOTE_CLI_PATH), "--bridge", "--root", str(root)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                bufsize=1,
                env=env,
            )
            try:
                assert bridge_proc.stdout is not None and bridge_proc.stdin is not None
                ready_line = bridge_proc.stdout.readline()
                self.assertTrue(ready_line, f"Bridge exited early: {bridge_proc.stderr.read() if bridge_proc.stderr else ''}")
                ready_msg = json.loads(ready_line)
                self.assertEqual(ready_msg.get("type"), "bridge_ready")
                sock_path = Path(ready_msg["socket"])
                self.assertTrue(sock_path.exists())

                def _local_responder() -> None:
                    while True:
                        assert bridge_proc.stdout is not None and bridge_proc.stdin is not None
                        ln = bridge_proc.stdout.readline()
                        if not ln:
                            break
                        req = json.loads(ln)
                        res = execute_request_dict(
                            req=req,
                            root=root,
                            python_exe=sys.executable,
                            allowlist=set(DEFAULT_ALLOWLIST),
                            allow_all=False,
                            confirm=False,
                            max_timeout=20.0,
                            quiet=True,
                        )
                        bridge_proc.stdin.write(json.dumps(res, ensure_ascii=False) + "\n")
                        bridge_proc.stdin.flush()

                t = threading.Thread(target=_local_responder, daemon=True)
                t.start()

                r_ping = subprocess.run(
                    [sys.executable, str(REMOTE_CLI_PATH), "--root", str(root), "--ping"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=10,
                    env=env,
                )
                self.assertEqual(r_ping.returncode, 0, r_ping.stderr)
                self.assertIn("Transport=ssh-bridge", r_ping.stdout)

                r_exec = subprocess.run(
                    [sys.executable, str(REMOTE_CLI_PATH), "--root", str(root), "python", "-c", "print('BRIDGE_HI')"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=10,
                    env=env,
                )
                self.assertEqual(r_exec.returncode, 0, r_exec.stderr)
                self.assertIn("BRIDGE_HI", r_exec.stdout)
            finally:
                if bridge_proc.stdin:
                    try:
                        bridge_proc.stdin.close()
                    except OSError:
                        pass
                bridge_proc.wait(timeout=5)

    def test_runner_tolerates_remote_clock_skew(self) -> None:
        with tempfile.TemporaryDirectory(prefix="cern-skew-") as tmpdir:
            root = Path(tmpdir).resolve()
            req_dir, res_dir = queue_paths(root)
            stop_evt = threading.Event()
            t = threading.Thread(
                target=run_daemon,
                kwargs={"root": root, "poll": 0.05, "stop_event": stop_evt, "quiet": True},
                daemon=True,
            )
            t.start()
            try:
                time.sleep(0.2)
                req_id = "skew-test-001"
                atomic_write_json(
                    req_dir / f"{req_id}.json",
                    {
                        "id": req_id,
                        "type": "exec",
                        "argv": ["python", "-c", "print('SKEW_OK')"],
                        "cwd": ".",
                        "timeout_sec": 10,
                        "created_at": time.time() - 3600.0,
                    },
                )
                deadline = time.monotonic() + 5.0
                res = None
                while time.monotonic() < deadline:
                    res = read_json_safely(res_dir / f"{req_id}.json")
                    if res is not None:
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(res, "Runner did not respond to skewed-clock request")
                self.assertEqual(res["exit_code"], 0)
                self.assertIn("SKEW_OK", res["stdout"])
            finally:
                stop_evt.set()
                t.join(timeout=3.0)


if __name__ == "__main__":
    unittest.main()
