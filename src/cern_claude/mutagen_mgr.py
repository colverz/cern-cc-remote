"""内置 Mutagen 二进制托管、平台识别、安全解压与同步管理模块。"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Dict, Optional, Tuple

from cern_claude import __version__, ui
from cern_claude.protocol import is_within_root


DEFAULT_MUTAGEN_VERSION = "v0.18.1"
MANAGED_BIN_DIR = Path.home() / ".cern-claude" / "bin"


def quote_remote_path(remote_dir: str) -> str:
    """安全转义远端路径，同时保留开头的 `~/` 以便远端 shell 正常展开家目录。"""
    import shlex

    if remote_dir == "~":
        return "~"
    if remote_dir.startswith("~/"):
        rest = remote_dir[2:]
        return "~/" + shlex.quote(rest) if rest else "~"
    return shlex.quote(remote_dir)


def detect_platform_asset(
    sys_platform: Optional[str] = None,
    machine: Optional[str] = None,
    version: str = DEFAULT_MUTAGEN_VERSION,
    mirror: Optional[str] = None,
) -> Tuple[str, str, str]:
    """返回 (os_tag, asset_filename, download_url)。"""
    plat = (sys_platform or sys.platform).lower()
    arch_raw = (machine or platform.machine()).lower()

    if plat.startswith("win"):
        os_tag = "windows"
        ext = ".zip"
    elif plat == "darwin":
        os_tag = "darwin"
        ext = ".tar.gz"
    elif plat.startswith("linux"):
        os_tag = "linux"
        ext = ".tar.gz"
    else:
        raise RuntimeError(f"暂不支持自动下载 Mutagen 的操作系统: {plat}")

    if arch_raw in ("x86_64", "amd64"):
        arch_tag = "amd64"
    elif arch_raw in ("arm64", "aarch64"):
        arch_tag = "arm64"
    else:
        raise RuntimeError(f"暂不支持自动下载 Mutagen 的 CPU 架构: {arch_raw}")

    asset_name = f"mutagen_{os_tag}_{arch_tag}_{version}{ext}"
    github_url = f"https://github.com/mutagen-io/mutagen/releases/download/{version}/{asset_name}"

    if mirror:
        if "{asset}" in mirror:
            url = mirror.format(version=version, asset=asset_name)
        elif mirror.endswith("/"):
            url = mirror + github_url
        else:
            url = f"{mirror.rstrip('/')}/{asset_name}"
    else:
        url = github_url

    return os_tag, asset_name, url


def _managed_binary_name(sys_platform: Optional[str] = None) -> str:
    plat = (sys_platform or sys.platform).lower()
    return "mutagen.exe" if plat.startswith("win") else "mutagen"


def find_mutagen(managed_dir: Optional[Path] = None) -> Tuple[Optional[str], Optional[str]]:
    """优先查找 ~/.cern-claude/bin 下的托管 Mutagen，其次回退系统 PATH。"""
    base = managed_dir or MANAGED_BIN_DIR
    candidate = base / _managed_binary_name()
    if candidate.is_file():
        return str(candidate), "managed"

    sys_bin = shutil.which("mutagen")
    if sys_bin:
        return sys_bin, "system"
    return None, None


def _validate_archive_member(target_dir: Path, member_name: str) -> Path:
    norm = member_name.replace("\\", "/")
    if norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":"):
        raise ValueError(f"拒绝解压绝对路径归档成员: {member_name}")
    posix = PurePosixPath(norm)
    if ".." in posix.parts:
        raise ValueError(f"拒绝解压包含路径穿越的归档成员: {member_name}")
    dest = (target_dir / posix.name).resolve()
    if not is_within_root(target_dir.resolve(), dest):
        raise ValueError(f"拒绝解压越出目标目录的归档成员: {member_name}")
    return dest


def _extract_mutagen_archive(archive_path: Path, target_dir: Path) -> Dict[str, Path]:
    target_dir.mkdir(parents=True, exist_ok=True)
    target_names = {"mutagen", "mutagen.exe", "mutagen-agents.tar.gz"}
    extracted: Dict[str, Path] = {}

    suffix_lower = archive_path.name.lower()
    if suffix_lower.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            for info in zf.infolist():
                # 先校验全部成员，防止恶意路径穿越条目潜伏
                _validate_archive_member(target_dir, info.filename)
                if info.is_dir():
                    continue
                base_name = PurePosixPath(info.filename.replace("\\", "/")).name
                if base_name in target_names:
                    dest = (target_dir / base_name).resolve()
                    with zf.open(info, "r") as src, open(dest, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    extracted[base_name] = dest
    elif suffix_lower.endswith((".tar.gz", ".tgz")):
        with tarfile.open(archive_path, "r:gz") as tf:
            for member in tf.getmembers():
                _validate_archive_member(target_dir, member.name)
                if not member.isfile():
                    continue
                base_name = PurePosixPath(member.name.replace("\\", "/")).name
                if base_name in target_names:
                    dest = (target_dir / base_name).resolve()
                    src = tf.extractfile(member)
                    if src is None:
                        continue
                    with src, open(dest, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    extracted[base_name] = dest
    else:
        raise ValueError(f"不支持的压缩包格式: {archive_path.name} (仅支持 .zip / .tar.gz)")

    if "mutagen" not in extracted and "mutagen.exe" not in extracted:
        raise RuntimeError(f"归档 {archive_path.name} 中未找到 mutagen 可执行文件。")
    if "mutagen-agents.tar.gz" not in extracted:
        raise RuntimeError(
            f"归档 {archive_path.name} 缺少 mutagen-agents.tar.gz（Mutagen 无法向远端自动部署 agent）。"
        )

    for key in ("mutagen", "mutagen.exe"):
        if key in extracted and os.name != "nt":
            os.chmod(extracted[key], 0o755)
    return extracted


def install_mutagen(
    version: str = DEFAULT_MUTAGEN_VERSION,
    proxy: Optional[str] = None,
    mirror: Optional[str] = None,
    from_archive: Optional[Path] = None,
    target_dir: Optional[Path] = None,
    verify_exec: bool = True,
) -> Path:
    """下载或从本地压缩包安装托管版 Mutagen (含 mutagen-agents.tar.gz)。"""
    dest_dir = (target_dir or MANAGED_BIN_DIR).resolve()

    if from_archive is not None:
        archive = Path(from_archive).expanduser().resolve()
        if not archive.is_file():
            raise FileNotFoundError(f"找不到指定的本地归档文件: {archive}")
        extracted = _extract_mutagen_archive(archive, dest_dir)
    else:
        _, asset_name, url = detect_platform_asset(version=version, mirror=mirror)
        ui.step("DL", f"正在下载 Mutagen ({version}): {url}")
        handlers = []
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        opener = urllib.request.build_opener(*handlers)
        req = urllib.request.Request(url, headers={"User-Agent": f"cern-claude/{__version__}"})

        with tempfile.TemporaryDirectory(prefix="cern-mutagen-dl-") as tmpdir:
            tmp_archive = Path(tmpdir) / asset_name
            with opener.open(req, timeout=60) as resp, open(tmp_archive, "wb") as out:
                shutil.copyfileobj(resp, out)
            extracted = _extract_mutagen_archive(tmp_archive, dest_dir)

    bin_path = extracted.get("mutagen.exe") or extracted.get("mutagen")
    assert bin_path is not None

    if verify_exec:
        ver = subprocess.run(
            [str(bin_path), "version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if ver.returncode != 0:
            raise RuntimeError(f"Mutagen 安装校验失败: {ver.stderr.strip()}")
        ui.ok(f"Mutagen 已就绪: {bin_path} (version {ver.stdout.strip()})")
    return bin_path


def ensure_mutagen_sync(mutagen_bin: str, root: Path, host: str, remote_dir: str) -> bool:
    """确保远端目录存在并启动或恢复当前目录的 Mutagen 项目同步。"""
    remote_expr = quote_remote_path(remote_dir)
    subprocess.run(
        ["ssh", host, f"mkdir -p {remote_expr}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    listed = subprocess.run(
        [mutagen_bin, "project", "list"],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if listed.returncode == 0:
        ui.step("SYNC", "检测到已有 Mutagen 项目会话，正在恢复同步...")
        res = subprocess.run(
            [mutagen_bin, "project", "resume"],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if res.returncode == 0:
            ui.ok(f"Mutagen 同步运行中 -> {host}:{remote_dir}")
            return True

    ui.step("SYNC", f"启动 Mutagen 项目同步 -> {host}:{remote_dir}")
    started = subprocess.run([mutagen_bin, "project", "start"], cwd=str(root))
    if started.returncode == 0:
        ui.ok("Mutagen 项目同步已启动。")
        return True

    ui.fail("Mutagen 启动失败，请执行 `mutagen project list` 查看详情。")
    return False


def get_mutagen_project_status(mutagen_bin: str, root: Path) -> Tuple[bool, str]:
    """查询当前项目 Mutagen 同步会话状态，不影响其他项目。"""
    res = subprocess.run(
        [mutagen_bin, "project", "list"],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = (res.stdout or res.stderr or "").strip()
    return res.returncode == 0, output


def stop_mutagen_sync(mutagen_bin: str, root: Path, terminate: bool = False) -> bool:
    action = "terminate" if terminate else "pause"
    res = subprocess.run(
        [mutagen_bin, "project", action],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode == 0:
        ui.ok(f"Mutagen 已执行 `{action}`")
        return True
    ui.warn(f"Mutagen `{action}` 未执行（可能当前无运行中的同步会话）")
    return False
