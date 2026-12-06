"""项目管理、幂等脚手架生成与 host 一键切换模块。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from cern_claude.protocol import queue_paths


CONFIG_FILENAME = ".cern-claude.json"
CLAUDE_MD_START = "<!-- cern-claude:start -->"
CLAUDE_MD_END = "<!-- cern-claude:end -->"


def sanitize_session_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", name).strip("-")
    return cleaned or "research"


def default_remote_dir(project_name: str) -> str:
    return f"~/synced/{sanitize_session_name(project_name)}"


def load_project_config(root: Path) -> Dict[str, Any]:
    cfg_path = root / CONFIG_FILENAME
    if not cfg_path.is_file():
        return {}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_project_config(root: Path, cfg: Dict[str, Any]) -> Path:
    cfg_path = root / CONFIG_FILENAME
    cfg_path.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return cfg_path


def render_mutagen_yml(project_name: str, host: str, remote_dir: str) -> str:
    session_key = sanitize_session_name(project_name)
    return (
        "# 由 `cern-claude init` 自动生成；可通过 `cern-claude switch <host>` 一键切换远端目标。\n"
        "sync:\n"
        "  defaults:\n"
        "    mode: \"two-way-safe\"\n"
        "    flushOnCreate: true\n"
        "    ignore:\n"
        "      vcs: false\n"
        "      paths:\n"
        "        # 忽略 .git 与本地管理配置：保持远端工作目录纯净，防误改且由本地 PC 统一提交\n"
        "        - \"/.git\"\n"
        "        - \"/.git/**\"\n"
        "        - \"/mutagen.yml\"\n"
        "        - \"/mutagen.yml.lock\"\n"
        "        - \"/.cern-claude.json\"\n"
        "        # 忽略敏感凭据\n"
        "        - \".env\"\n"
        "        - \".env.*\"\n"
        "        - \"*.pem\"\n"
        "        - \"*.key\"\n"
        "        - \"*keytab*\"\n"
        "        # 忽略大体积物理数据与二进制文件\n"
        "        - \"*.root\"\n"
        "        - \"*.h5\"\n"
        "        - \"*.hdf5\"\n"
        "        - \"*.parquet\"\n"
        "        - \"*.npz\"\n"
        "        - \"*.npy\"\n"
        "        - \"*.tar.gz\"\n"
        "        - \"*.zip\"\n"
        "        # 忽略本地与远端各自管理的依赖及缓存\n"
        "        - \"node_modules\"\n"
        "        - \"node_modules/**\"\n"
        "        - \".venv\"\n"
        "        - \".venv/**\"\n"
        "        - \"venv\"\n"
        "        - \"venv/**\"\n"
        "        - \"__pycache__\"\n"
        "        - \"__pycache__/**\"\n"
        "        - \".pytest_cache\"\n"
        "        - \".mypy_cache\"\n"
        "        - \"build\"\n"
        "        - \"build/**\"\n"
        "        - \"dist\"\n"
        "        - \"dist/**\"\n"
        "        - \".DS_Store\"\n"
        "        - \"Thumbs.db\"\n"
        "        # 关键：忽略原子写入过程中的 .tmp，同时保留 .claude-run/ 用于 pc-run 通信\n"
        "        - \"*.tmp\"\n"
        "        - \".claude-run/runner.log\"\n"
        "\n"
        f"  {session_key}:\n"
        "    alpha: \".\"\n"
        f"    beta: \"{host}:{remote_dir}\"\n"
    )


def render_claude_md_block() -> str:
    return (
        f"{CLAUDE_MD_START}\n"
        "## 项目构建与测试执行规范\n\n"
        "1. **轻量检查（直接在本机执行）**：查看文件、简单 `ruff`/`mypy` 静态检查或轻量脚本直接在本机执行。\n"
        "2. **编译、完整测试套件或需要目标环境/GPU（自主决定调用外部 Runner）**：\n"
        "   - 若已配置 MCP 工具，可直接调用 `run_on_pc` / `ping_pc`；\n"
        "   - 或通过命令行调用：`pc-run <命令> [参数...]`（例如 `pc-run pytest tests/ -v`、`pc-run --ping`）。\n"
        "   - 传参时请注意保持跨平台兼容（目标执行端可能为 Windows 或 Linux）。\n"
        "3. **避免无效触发**：仅修改注释/文档或处于重构中间态时，请勿无谓触发构建/测试。\n"
        "4. **队列边界**：严禁手动读写 `.claude-run/` 目录下的内部文件，也勿尝试访问项目目录外路径。\n"
        f"{CLAUDE_MD_END}\n"
    )


def upsert_claude_md(root: Path) -> Path:
    claude_path = root / "CLAUDE.md"
    block = render_claude_md_block()
    if not claude_path.is_file():
        claude_path.write_text("# 项目协作规范\n\n" + block, encoding="utf-8", newline="\n")
        return claude_path

    existing = claude_path.read_text(encoding="utf-8")
    pattern = re.compile(
        re.escape(CLAUDE_MD_START) + r".*?" + re.escape(CLAUDE_MD_END) + r"\n?",
        re.DOTALL,
    )
    if pattern.search(existing):
        updated = pattern.sub(block, existing, count=1)
    else:
        sep = "\n\n" if existing and not existing.endswith("\n\n") else ("\n" if existing.endswith("\n") else "")
        if existing.endswith("\n") and not existing.endswith("\n\n"):
            sep = "\n"
        elif not existing:
            sep = ""
        updated = existing + sep + block
    claude_path.write_text(updated, encoding="utf-8", newline="\n")
    return claude_path


def ensure_gitignore_entries(root: Path, entries: List[str]) -> Path:
    gi_path = root / ".gitignore"
    existing_lines: List[str] = []
    if gi_path.is_file():
        existing_lines = gi_path.read_text(encoding="utf-8").splitlines()

    existing_set = {line.strip() for line in existing_lines}
    added = [item for item in entries if item not in existing_set]
    if added or not gi_path.is_file():
        new_lines = list(existing_lines) + added
        text = "\n".join(new_lines).rstrip("\n") + "\n"
        gi_path.write_text(text, encoding="utf-8", newline="\n")
    return gi_path


def scaffold_project(
    root: Path,
    host: str,
    remote_dir: Optional[str] = None,
    force: bool = False,
) -> Dict[str, Any]:
    root = root.resolve()
    project_name = root.name or "research"
    resolved_remote = remote_dir or default_remote_dir(project_name)

    existing_cfg = load_project_config(root)
    cfg: Dict[str, Any] = {
        "project_name": existing_cfg.get("project_name") or project_name,
        "host": host,
        "remote_dir": resolved_remote,
        "allow": existing_cfg.get("allow", []),
        "confirm": bool(existing_cfg.get("confirm", False)),
    }
    cfg_path = save_project_config(root, cfg)

    mutagen_path = root / "mutagen.yml"
    mutagen_written = False
    if force or not mutagen_path.exists():
        mutagen_path.write_text(
            render_mutagen_yml(cfg["project_name"], host, resolved_remote),
            encoding="utf-8",
            newline="\n",
        )
        mutagen_written = True

    claude_path = upsert_claude_md(root)
    gi_path = ensure_gitignore_entries(
        root,
        [".claude-run/", ".cern-claude.json", "mutagen.yml", "mutagen.yml.lock"],
    )

    req_dir, res_dir = queue_paths(root)
    req_dir.mkdir(parents=True, exist_ok=True)
    res_dir.mkdir(parents=True, exist_ok=True)

    return {
        "config": cfg,
        "config_path": cfg_path,
        "mutagen_path": mutagen_path,
        "mutagen_written": mutagen_written,
        "claude_path": claude_path,
        "gitignore_path": gi_path,
    }


def switch_host(
    root: Path,
    new_host: str,
    new_remote_dir: Optional[str] = None,
) -> Dict[str, Any]:
    root = root.resolve()
    cfg = load_project_config(root)
    project_name = cfg.get("project_name") or root.name or "research"
    old_host = cfg.get("host", "")
    target_remote_dir = new_remote_dir or cfg.get("remote_dir") or default_remote_dir(project_name)

    cfg["project_name"] = project_name
    cfg["host"] = new_host
    cfg["remote_dir"] = target_remote_dir
    save_project_config(root, cfg)

    mutagen_path = root / "mutagen.yml"
    if mutagen_path.is_file():
        content = mutagen_path.read_text(encoding="utf-8")
        new_beta_line = f'    beta: "{new_host}:{target_remote_dir}"'
        updated, count = re.subn(
            r'^\s*beta:\s*["\']?[^"\'\r\n]+["\']?\s*$',
            new_beta_line,
            content,
            flags=re.MULTILINE,
        )
        if count == 0:
            updated = render_mutagen_yml(project_name, new_host, target_remote_dir)
        mutagen_path.write_text(updated, encoding="utf-8", newline="\n")
    else:
        mutagen_path.write_text(
            render_mutagen_yml(project_name, new_host, target_remote_dir),
            encoding="utf-8",
            newline="\n",
        )

    return {
        "old_host": old_host,
        "new_host": new_host,
        "remote_dir": target_remote_dir,
        "mutagen_path": mutagen_path,
    }
