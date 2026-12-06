"""零依赖终端 UI 辅助模块（自动适配 TTY / NO_COLOR 与 UTF-8）。"""

from __future__ import annotations

import os
import sys
from typing import Iterable, Optional, Sequence, TextIO


_RESET = "\033[0m"
_BOLD = "\033[1m"
_DIM = "\033[2m"
_RED = "\033[31m"
_GREEN = "\033[32m"
_YELLOW = "\033[33m"
_BLUE = "\033[34m"
_CYAN = "\033[36m"


def ensure_utf8_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass


def supports_color(stream: Optional[TextIO] = None) -> bool:
    target = stream or sys.stdout
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    try:
        return bool(target.isatty())
    except OSError:
        return False


def _fmt(text: str, code: str, stream: Optional[TextIO] = None) -> str:
    if not supports_color(stream):
        return text
    return f"{code}{text}{_RESET}"


def banner(title: str, subtitle: str = "") -> None:
    line = "=" * max(48, len(title) + 8)
    print(_fmt(line, _DIM))
    print(_fmt(f"  {title}", _BOLD + _CYAN))
    if subtitle:
        print(_fmt(f"  {subtitle}", _DIM))
    print(_fmt(line, _DIM))


def step(idx: str, msg: str) -> None:
    tag = _fmt(f"[{idx}]", _BOLD + _BLUE)
    print(f"{tag} {msg}")


def ok(msg: str) -> None:
    tag = _fmt("[OK]", _BOLD + _GREEN)
    print(f"{tag} {msg}")


def info(msg: str) -> None:
    tag = _fmt("[INFO]", _BOLD + _CYAN)
    print(f"{tag} {msg}")


def warn(msg: str, stream: Optional[TextIO] = None) -> None:
    target = stream or sys.stdout
    tag = _fmt("[WARN]", _BOLD + _YELLOW, target)
    print(f"{tag} {msg}", file=target)


def fail(msg: str, stream: Optional[TextIO] = None) -> None:
    target = stream or sys.stderr
    tag = _fmt("[FAIL]", _BOLD + _RED, target)
    print(f"{tag} {msg}", file=target)


def dim(msg: str) -> str:
    return _fmt(msg, _DIM)


def print_table(headers: Sequence[str], rows: Iterable[Sequence[str]]) -> None:
    all_rows = [list(headers), *[list(r) for r in rows]]
    if not all_rows:
        return
    widths = [max(len(str(row[i])) for row in all_rows) for i in range(len(headers))]
    sep = "  "
    header_line = sep.join(str(headers[i]).ljust(widths[i]) for i in range(len(headers)))
    divider = sep.join("-" * widths[i] for i in range(len(headers)))
    print(_fmt(header_line, _BOLD))
    print(_fmt(divider, _DIM))
    for row in all_rows[1:]:
        line = sep.join(str(row[i]).ljust(widths[i]) for i in range(len(headers)))
        print(line)
