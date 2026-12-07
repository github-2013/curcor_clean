"""打开 SwiftUI 窗口。窗口程序在项目旁的「Archive Clean.app」里。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def run() -> int:
    app = Path(__file__).resolve().parents[1] / "Archive Clean.app"
    if not app.is_dir():
        print("找不到 %s。请先在项目目录编译窗口。" % app, file=sys.stderr)
        return 1
    completed = subprocess.run(["open", str(app)], check=False)
    return completed.returncode
