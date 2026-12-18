"""動作の記録（診断ログ）。ライブ記録の不調を調べるため、音声の届き方・発話検出・認識の状況を残す。

- 書き込み先はデータフォルダーの logs\\（音声や本文は書かない。件数・時間・音量だけ）。
- 端末（黒いウィンドウ）には書かない。Windows では端末をクリックして選択状態にすると、端末へ書き込む
  処理が止まってしまうため（取得中の音声まで止まる）。
- 古いログは新しいものから 10 個だけ残す。
"""

from __future__ import annotations

import threading
import warnings
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional

KEEP = 10


class Diag:
    def __init__(self):
        self.path: Optional[Path] = None
        self._lock = threading.Lock()
        self.counters: Dict[str, int] = {}

    def configure(self, folder: Path, prefix: str = "web") -> Path:
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        old = sorted(folder.glob(f"{prefix}-*.log"))
        for p in old[: max(0, len(old) - (KEEP - 1))]:
            try:
                p.unlink()
            except OSError:
                pass
        self.path = folder / f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}.log"
        self.write("診断ログを開始しました")
        return self.path

    def write(self, msg: str) -> None:
        if self.path is None:
            return
        line = f"{datetime.now():%H:%M:%S.%f}"[:-3] + f" {msg}\n"
        with self._lock:
            try:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(line)
            except OSError:
                pass

    info = write

    def error(self, msg: str) -> None:
        self.count("errors")
        self.write("[エラー] " + msg)

    def count(self, key: str, n: int = 1) -> None:
        with self._lock:
            self.counters[key] = self.counters.get(key, 0) + n

    def take(self, key: str) -> int:
        with self._lock:
            return self.counters.pop(key, 0)


diag = Diag()


def install_warning_hook() -> None:
    """警告（音声取得ライブラリの「データの途切れ」など）を端末ではなく診断ログへ送る。"""

    def show(message, category, filename, lineno, file=None, line=None):
        name = category.__name__
        if "discontinuity" in str(message):
            diag.count("discontinuity")  # 何度も出るので回数だけ数える
            return
        diag.write(f"[警告] {name}: {message}（{Path(filename).name}:{lineno}）")

    warnings.showwarning = show
    warnings.filterwarnings("always", message="data discontinuity")  # 途切れは毎回数える


def disable_console_quick_edit() -> bool:
    """Windows の端末の「簡易編集モード」を切る。クリックで処理が止まる事故を防ぐ。"""
    import sys

    if sys.platform != "win32":
        return False
    try:
        import ctypes

        k32 = ctypes.windll.kernel32
        h = k32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        mode = ctypes.c_uint32()
        if not k32.GetConsoleMode(h, ctypes.byref(mode)):
            return False
        ENABLE_QUICK_EDIT_MODE, ENABLE_EXTENDED_FLAGS = 0x0040, 0x0080
        return bool(k32.SetConsoleMode(h, (mode.value & ~ENABLE_QUICK_EDIT_MODE) | ENABLE_EXTENDED_FLAGS))
    except Exception:  # noqa: BLE001
        return False
