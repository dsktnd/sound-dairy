"""二重起動の防止と、Windows の起動時に自動で立ち上げる設定。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

from .settings import bundle_root

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "LocalTranscript"


class SingleInstance:
    """同じデータフォルダーを使うアプリが動いているかを、ファイルのロックで調べる。
    ロックは異常終了でも OS が外すので、残って起動できなくなることはない。"""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.url_file = self.root / "app.url"
        self._f = None

    def acquire(self) -> bool:
        self.root.mkdir(parents=True, exist_ok=True)
        f = open(self.root / "app.lock", "a+b")
        try:
            f.seek(0)
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self._f = f
        self.url_file.unlink(missing_ok=True)
        return True

    def publish(self, url: str) -> None:
        """動いているアプリの画面のアドレス（2 つ目の起動で、同じ画面を開くため）。"""
        self.url_file.write_text(url, encoding="utf-8")

    def running_url(self) -> Optional[str]:
        try:
            return self.url_file.read_text(encoding="utf-8").strip() or None
        except OSError:
            return None

    def release(self) -> None:
        if self._f is not None:
            self.url_file.unlink(missing_ok=True)
            self._f.close()  # ロックも外れる
            self._f = None


def launcher() -> Optional[Path]:
    root = bundle_root()
    bat = root / "LocalTranscript.bat" if root is not None else None
    return bat if sys.platform == "win32" and bat is not None and bat.is_file() else None


def autostart_command(bat: Path) -> str:
    return f'cmd.exe /c start "" /min "{bat}"'


def autostart_enabled(bat: Optional[Path] = None, name: str = RUN_NAME) -> Optional[bool]:
    """自動起動が有効か。この環境で使えなければ None。"""
    bat = bat or launcher()
    if bat is None:
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, name)[0] == autostart_command(bat)
    except OSError:
        return False


def set_autostart(on: bool, bat: Optional[Path] = None, name: str = RUN_NAME) -> None:
    """サインインしたときに起動する（いまの利用者だけ。管理者権限は不要）。"""
    bat = bat or launcher()
    if bat is None:
        raise RuntimeError("自動起動は Windows のポータブル版でだけ設定できます")
    import winreg

    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, autostart_command(bat))
        else:
            try:
                winreg.DeleteValue(k, name)
            except FileNotFoundError:
                pass
