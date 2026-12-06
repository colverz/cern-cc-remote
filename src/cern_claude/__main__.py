"""支持通过 `python -m cern_claude` 零安装直接运行。"""

from __future__ import annotations

import sys

from cern_claude.cli import main

if __name__ == "__main__":
    sys.exit(main())
