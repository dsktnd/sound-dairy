"""画面をアプリのような単独ウインドウで開く。

Windows に標準で入っている Microsoft Edge（なければ Google Chrome）の ``--app`` モードで、
アドレスバーやタブのない専用ウインドウを開く。プロファイルは Local Transcript 専用のフォルダー
（ポータブル版では ``data\\browser``）を使い、普段のブラウザの履歴・拡張機能とは混ざらない。

専用プロファイルなので、起動したブラウザのプロセスはウインドウを閉じるまで動き続ける。
これを見張り、ウインドウが閉じられたらエンジンを終了する（記録中なら保存してから）。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Iterable, List, Optional

# 起動してすぐ（この秒数未満で）終わったプロセスは、同じプロファイルで動いている別のウインドウへ
# 処理を渡しただけとみなし、ウインドウが閉じられたとは扱わない
HANDOFF_SEC = 4.0
WINDOW_SIZE = (1200, 860)


def _windows_candidates() -> Iterable[Path]:
    names = (("Microsoft", "Edge", "msedge.exe"), ("Google", "Chrome", "chrome.exe"))
    roots = [os.environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "ProgramW6432", "LOCALAPPDATA")]
    for vendor, product, exe in names:
        for root in roots:
            if root:
                yield Path(root) / vendor / product / "Application" / exe
        try:  # 既定以外の場所に入れた場合はレジストリの App Paths から探す
            import winreg

            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                for view in (0, winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                    try:
                        with winreg.OpenKey(hive, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}",
                                            0, winreg.KEY_READ | view) as k:
                            yield Path(winreg.QueryValue(k, None).strip('"'))
                    except OSError:
                        pass
        except ImportError:
            pass
        found = shutil.which(exe)
        if found:
            yield Path(found)


def _other_candidates() -> Iterable[Path]:
    if sys.platform == "darwin":
        for app in ("Microsoft Edge", "Google Chrome", "Chromium"):
            yield Path(f"/Applications/{app}.app/Contents/MacOS/{app}")
    for name in ("microsoft-edge", "microsoft-edge-stable", "google-chrome", "google-chrome-stable",
                 "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            yield Path(found)


def find_app_browser() -> Optional[Path]:
    """アプリ用ウインドウを開けるブラウザ（Edge → Chrome → Chromium）を探す。なければ None。"""
    env = os.environ.get("LOCALTRANSCRIPT_BROWSER")
    if env:
        return Path(env) if Path(env).is_file() else None
    cands = _windows_candidates() if sys.platform == "win32" else _other_candidates()
    for p in cands:
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    return None


def _prepare_profile(profile: Path) -> bool:
    """専用プロファイルを用意する。初めて使うときは True。"""
    profile.mkdir(parents=True, exist_ok=True)
    state = profile / "Local State"
    if state.exists():
        return False
    # ウインドウを閉じたあとにブラウザが裏で動き続けないようにする（閉じたことを検出するため）
    state.write_text(json.dumps({"background_mode": {"enabled": False}}), encoding="utf-8")
    return True


def app_command(browser: Path, url: str, profile: Path, first_run: bool) -> List[str]:
    cmd = [str(browser), f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
           "--no-default-browser-check", "--disable-background-mode", "--disable-background-networking",
           "--hide-crash-restore-bubble",
           "--disable-features=Translate"]
    if first_run:  # 2 回目以降は前回のウインドウの大きさ・位置をブラウザが覚えている
        cmd.append(f"--window-size={WINDOW_SIZE[0]},{WINDOW_SIZE[1]}")
    return cmd


class AppWindow:
    """専用ウインドウを開き、閉じられたら ``on_closed`` を呼ぶ。

    閉じたことは 2 通りで見張る。
    - 起動したブラウザのプロセスの終了（専用プロファイルなので、ふつうはウインドウを閉じるまで動き続ける）
    - 画面からの接続（``clients()``）が途切れたまま戻らないこと。ブラウザが自分を起動し直したり、
      動いている別のプロセスへ処理を渡したりして、起動したプロセスがすぐ終わる場合に備える
    画面がいつまでもつながらなければ、専用ウインドウは開けなかったとみなして ``fallback`` を呼ぶ。
    """

    CONNECT_SEC = 20.0  # 画面がつながるまで待つ時間
    GONE_SEC = 8.0  # 接続が途切れてから閉じたとみなすまで（再読み込み・再接続の猶予）

    def __init__(self, url: str, profile: Path, on_closed: Callable[[], None],
                 browser: Optional[Path] = None, popen=subprocess.Popen, clock=time.monotonic,
                 clients: Optional[Callable[[], int]] = None, busy: Callable[[], bool] = lambda: False,
                 fallback: Optional[Callable[[], None]] = None, log: Callable[[str], None] = lambda m: None,
                 tick: float = 0.25):
        self.url = url
        self.profile = Path(profile)
        self.on_closed = on_closed
        self.browser = browser
        self._popen = popen
        self._clock = clock
        self._clients = clients
        self._busy = busy
        self._fallback = fallback
        self._log = log
        self._tick = tick
        self.proc = None
        self._closing = False
        self._fired = threading.Lock()
        self._stop = threading.Event()
        self.connected = False
        self.fell_back = False

    def open(self) -> bool:
        """ウインドウを開く。開けるブラウザがなければ False（呼び出し側で普通のブラウザを開く）。"""
        browser = self.browser or find_app_browser()
        if browser is None:
            self._log("専用ウインドウ: Edge / Chrome が見つかりません")
            return False
        try:
            first = _prepare_profile(self.profile)
            kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
            if sys.platform == "win32":
                kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            started = self._clock()
            self.proc = self._popen(app_command(browser, self.url, self.profile, first), **kw)
        except OSError as e:
            self._log(f"専用ウインドウ: {browser} を起動できません（{e}）")
            return False
        self._log(f"専用ウインドウ: {browser} を起動しました" + ("（初回）" if first else ""))
        threading.Thread(target=self._watch, args=(started,), daemon=True, name="app-window").start()
        if self._clients is not None:
            threading.Thread(target=self._watch_clients, daemon=True, name="app-window-clients").start()
        return True

    def _closed(self, why: str) -> None:
        if self._closing or not self._fired.acquire(blocking=False):
            return
        self._log(f"専用ウインドウ: 閉じられました（{why}）")
        self.on_closed()

    def _watch(self, started: float) -> None:
        code = self.proc.wait()
        lived = self._clock() - started
        if self._closing:
            return
        self._log(f"専用ウインドウ: ブラウザのプロセスが終わりました（終了コード {code}、{lived:.1f} 秒）")
        # すぐ終わったのは、別のプロセスへの引き渡しか起動し直し。閉じたかどうかは接続で判断する
        if lived >= HANDOFF_SEC and not self.fell_back and (self.connected or self._clients is None):
            self._closed("ブラウザの終了")

    def _watch_clients(self) -> None:
        deadline = self._clock() + self.CONNECT_SEC
        while self._clients() <= 0:
            if self._closing or self._stop.wait(self._tick):
                return
            if self._clock() >= deadline:
                self.fell_back = True
                self._log(f"専用ウインドウ: {self.CONNECT_SEC:.0f} 秒待っても画面がつながらないため、既定のブラウザで開きます")
                if self._fallback:
                    self._fallback()
                return
        self.connected = True
        gone_since = None
        while not (self._closing or self._stop.wait(self._tick)):
            if self._clients() > 0:
                gone_since = None
                continue
            now = self._clock()
            gone_since = gone_since if gone_since is not None else now
            if now - gone_since >= self.GONE_SEC and not self._busy():
                self._closed("画面の接続が途切れました")
                return

    def ending(self) -> None:
        """エンジンが終わり始めた（以後ウインドウが閉じても ``on_closed`` を呼ばない）。"""
        self._closing = True
        self._stop.set()

    def close(self, wait: float = 3.0) -> None:
        """エンジンを終えるとき。画面が自分で閉じるのを少し待ち、残っていれば閉じる。"""
        self.ending()
        p = self.proc
        if p is None:
            return
        try:
            p.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            p.terminate()
        except Exception:  # noqa: BLE001  終了処理は止めない
            pass


__all__ = ["AppWindow", "find_app_browser", "app_command", "HANDOFF_SEC"]
