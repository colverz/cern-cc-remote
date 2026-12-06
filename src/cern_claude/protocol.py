"""Mutagen 文件队列协议与安全辅助函数。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Optional, Set, Tuple


QUEUE_DIR_NAME = ".claude-run"
REQUESTS_SUBDIR = "requests"
RESULTS_SUBDIR = "results"
MAX_OUTPUT_CHARS = 65536

DEFAULT_ALLOWLIST: Set[str] = {
    "python",
    "python3",
    "pytest",
    "make",
    "cmake",
    "ninja",
    "cargo",
    "ruff",
    "mypy",
    "go",
    "npm",
    "npx",
    "node",
    "gcc",
    "g++",
    "clang",
    "clang++",
    "nvidia-smi",
}


def queue_paths(root: Path) -> Tuple[Path, Path]:
    qdir = root / QUEUE_DIR_NAME
    return qdir / REQUESTS_SUBDIR, qdir / RESULTS_SUBDIR


def atomic_write_json(target: Path, payload: dict) -> None:
    """使用 .tmp -> fsync -> os.replace 原子写入，防止 Mutagen 同步半截文件。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f"{target.name}.tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2)
    with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, target)


def read_json_safely(path: Path) -> Optional[dict]:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def truncate_tail(text: str, limit: int = MAX_OUTPUT_CHARS) -> Tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    prefix = f"...[output truncated, showing last {limit} chars]...\n"
    return prefix + text[-limit:], True


def is_within_root(root: Path, target: Path) -> bool:
    try:
        root_r = str(root.resolve())
        target_r = str(target.resolve())
        return os.path.commonpath([root_r, target_r]) == root_r
    except ValueError:
        return False


def find_project_root(start_dir: Path, explicit_root: Optional[Path] = None) -> Path:
    if explicit_root is not None:
        return explicit_root.resolve()
    markers = (".cern-claude.json", QUEUE_DIR_NAME, "mutagen.yml", "CLAUDE.md", ".git")
    cur = start_dir.resolve()
    for candidate in (cur, *cur.parents):
        for marker in markers:
            if (candidate / marker).exists():
                return candidate
    return cur
