"""ブラウザで操作する画面（`sound-dairy web`）。

処理はこれまでどおりこの PC の Python で行い、画面だけをブラウザに表示する。独自の exe を使わないため、
ウイルス対策ソフトに誤検出されにくい。音声の取得（マイク・PC 再生音）も Python 側で行う。

- この PC からだけ接続できるよう 127.0.0.1 で待ち受け、起動ごとに作る合言葉（トークン）を確かめる。
  ほかのサイトのページからの呼び出し（CSRF・DNS リバインディング）も Host ヘッダーと合言葉で断る。
- イベントは Server-Sent Events（/api/events）、操作は JSON（/api/cmd）でやり取りする。
- 録音ファイルはブラウザから受け取り、データフォルダーの uploads に一時保存して処理後に消す。
"""

from __future__ import annotations

import hmac
import json
import os
import queue
import re
import secrets
import select
import socket
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Callable, Dict, List, Optional
from urllib.parse import parse_qs, urlsplit

import numpy as np

from . import __version__
from .diag import diag, disable_console_quick_edit, install_warning_hook
from .engine import Engine, _dispatch
from .settings import (DIRECTION_LABELS, DIRECTIONS, INTERVAL_PRESETS, SAMPLE_RATE, SOURCE_LABELS,
                       app_root, portable_home)

DEFAULT_PORT = 8765
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/index.html": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8"),
          "/icon.svg": ("icon.svg", "image/svg+xml")}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")

# 画面から使えるエンジンのコマンド（音声の送信・終了は画面からは使わない）
PASS_THROUGH = {
    "set_direction", "mute", "check_file", "file_queue", "history", "retranslate", "rerun_summary",
    "export", "delete_preview", "delete", "record", "settings_get", "settings_set", "models",
    "models_import", "models_reload", "status", "rename_speakers", "calendar", "set_recorded_at",
    "recorded_from_name", "recorded_from_names_preview", "recorded_from_names_apply", "resume_file", "organize_preview", "organize_apply", "cancel_regroup",
    "my_voice_state", "my_voice_add", "my_voice_remove", "my_voice_clear",
}


class EventHub:
    """エンジンのイベントを、接続中のすべての画面（ブラウザのタブ）へ配る。"""

    MAX_QUEUE = 2000

    def __init__(self):
        self._subs: List[queue.Queue] = []
        self._lock = threading.Lock()
        self.hooks: List[Callable[[dict], None]] = []

    def emit(self, ev: dict) -> None:
        for h in self.hooks:
            try:
                h(ev)
            except Exception:  # noqa: BLE001  画面への配信を止めない
                pass
        data = json.dumps(ev, ensure_ascii=False, default=str)
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(data)
            except queue.Full:  # 読まれていない画面（裏のタブなど）。音量表示は捨ててよい
                pass

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(self.MAX_QUEUE)
        with self._lock:
            self._subs.append(q)
        return q

    def clients(self) -> int:
        """接続中の画面の数。"""
        with self._lock:
            return len(self._subs)

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)


class DemoCapture:
    """デモ用の音声取得: 発話（音）と無音を交互に流す。機器もモデルもない環境で画面を確かめる。"""

    BLOCK = 1600  # 0.1 秒

    def __init__(self, source: str, device_name, on_audio, on_error):
        self.source, self.on_audio = source, on_audio
        self.name = f"デモ音声（{SOURCE_LABELS.get(source, source)}）"
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"demo-{source}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)

    def _run(self) -> None:
        # マイクは 2.5 秒話して 3 秒黙る。PC 音声は少しずらす
        period, talk = 5.5, 2.5
        offset = 0.0 if self.source == "mic" else 2.0
        t = 0.0
        next_at = time.monotonic()
        while not self._stop.is_set():
            n = np.arange(self.BLOCK)
            on = ((t + offset) % period) < talk
            amp = 0.3 if on else 0.0
            block = (amp * np.sin(2 * np.pi * 220 * (n / SAMPLE_RATE + t))).astype(np.float32)
            self.on_audio(self.source, block)
            t += self.BLOCK / SAMPLE_RATE
            next_at += self.BLOCK / SAMPLE_RATE
            self._stop.wait(max(0.0, next_at - time.monotonic()))


def _real_capture(source, device_name, on_audio, on_error):
    from .capture import CaptureThread

    return CaptureThread(source, device_name, on_audio, on_error)


class WebApp:
    """画面からの操作を受けてエンジンと音声取得を動かす。"""

    def __init__(self, engine_factory: Callable[[Callable[[dict], None]], Engine], demo: bool = False,
                 capture_factory=None, drives=None, import_interval: float = 3.0):
        self.hub = EventHub()
        self.demo = demo
        self.engine = engine_factory(self.hub.emit)
        self.capture_factory = capture_factory or (DemoCapture if demo else _real_capture)
        self.captures: Dict[str, object] = {}
        self._live_lock = threading.Lock()
        self._download: Optional[threading.Thread] = None
        self.uploads = self.engine.root / "uploads"
        self.hub.hooks.append(self._after_record)
        self.quit_requested = threading.Event()
        self._clean_uploads()
        self._watchdog = threading.Thread(target=self._watch_captures, name="capture-watch", daemon=True)
        self._watchdog.start()
        # 前回閉じたときに残っていたファイルを続きから処理する
        self.resumed_files = 0
        try:
            self.resumed_files = self.engine.resume_pending()
        except Exception as e:  # noqa: BLE001  起動は止めない
            diag.error(f"前回の続きを始められません: {e}")
        # 外部デバイスの見張り（デモでは、試験用のドライブを渡したときだけ）
        from .autoimport import AutoImporter, list_drives

        self.importer = AutoImporter(self.engine, self.hub.emit,
                                     drives or ((lambda: []) if demo else list_drives), import_interval)
        self.importer.start()

    def busy(self) -> bool:
        return self.engine.busy() or self.importer.active

    # --- 音声の取得 ---
    def _device(self, source: str) -> Optional[str]:
        s = self.engine.settings
        return s.mic_device if source == "mic" else s.pc_device

    def _open_captures(self, sources) -> None:
        """入力機器を開く。1 つでも開けなければ、開いた分も閉じてから理由を返す。"""
        opened = {}
        try:
            for src in sources:
                opened[src] = self.capture_factory(src, self._device(src), self._on_audio, self._on_capture_error)
        except Exception as e:
            for c in opened.values():
                try:
                    c.stop()
                except Exception:  # noqa: BLE001
                    pass
            label = SOURCE_LABELS.get(src, src)
            raise RuntimeError(f"{label}の入力機器を開けません: {e}") from e
        self.captures = opened
        live = self.engine.live
        if live.state == "paused":
            for src in opened:
                if live.lost[src]:
                    live.input_restored(src)
            live.resume()  # start が直ちに渡す先頭の音声・機器エラーも受け取る
        try:
            for src, c in opened.items():
                c.start()
                diag.write(f"入力機器を開きました: {src} = {getattr(c, 'name', '')}")
                self.hub.emit({"type": "device", "source": src, "name": getattr(c, "name", "")})
        except Exception:
            live.pause()
            self._close_captures()
            raise

    def _close_captures(self) -> None:
        caps, self.captures = self.captures, {}
        for c in caps.values():
            try:
                c.stop()
            except Exception:  # noqa: BLE001
                pass

    def _on_audio(self, source: str, samples: np.ndarray, arrived: Optional[float] = None) -> None:
        live = self.engine.live
        if live is not None:
            live.feed(source, samples, arrived=arrived)

    def _on_capture_error(self, source: str, message: str) -> None:
        diag.error(f"入力機器のエラー（{source}）: {message}")
        live = self.engine.live
        if live is not None and live.state == "listening":
            live.input_lost(source, message)

    STALL_SEC = 5.0  # 入力機器から音声がこれだけ届かなければ開き直す

    def _watch_captures(self) -> None:
        """入力機器から音声が届かなくなった（機器・ドライバーの不調）ときに開き直す。"""
        while not self.quit_requested.wait(1.0):
            live = self.engine.live
            if live is None or live.state != "listening":
                continue
            with self._live_lock:
                if live is not self.engine.live or live.state != "listening" or self.quit_requested.is_set():
                    continue
                stalled = [(s, c) for s, c in self.captures.items()
                           if time.monotonic() - getattr(c, "last_audio", time.monotonic()) > self.STALL_SEC]
                for src, cap in stalled:
                    label = SOURCE_LABELS.get(src, src)
                    diag.error(f"{label}の音声が {self.STALL_SEC:.0f} 秒届かないため、入力機器を開き直します")
                    try:
                        cap.stop()
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        new = self.capture_factory(src, self._device(src), self._on_audio, self._on_capture_error)
                        self.captures[src] = new
                        if live.lost.get(src):
                            live.input_restored(src)
                        new.start()
                        self.hub.emit({"type": "status", "message": f"{label}の音声が届かなくなったため、入力機器を開き直しました"})
                    except Exception as e:  # noqa: BLE001
                        self.captures.pop(src, None)
                        self._on_capture_error(src, f"開き直せません: {e}")

    # --- ファイルの受け取り ---
    def save_upload(self, name: str, stream, length: int) -> Path:
        self.uploads.mkdir(parents=True, exist_ok=True)
        base = Path(name).name or "audio"
        base = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", base)[-120:]
        dest = self.uploads / f"{uuid.uuid4().hex[:8]}_{base}"
        remaining = length
        with open(dest, "wb") as f:
            while remaining > 0:
                chunk = stream.read(min(1 << 20, remaining))
                if not chunk:
                    break
                f.write(chunk)
                remaining -= len(chunk)
        if remaining:
            dest.unlink(missing_ok=True)
            raise RuntimeError("ファイルの受け取りが途中で切れました")
        return dest

    def _is_upload(self, path) -> bool:
        try:
            return Path(path).resolve().parent == self.uploads.resolve()
        except OSError:
            return False

    def _after_record(self, ev: dict) -> None:
        """最後まで処理した受け取りファイルを消す（記録の本文・履歴は残る）。
        途中で止まったもの（キャンセル・アプリを閉じた）は、続きから処理できるよう残す。"""
        if ev.get("type") != "record_finished" or ev.get("status") != "completed":
            return
        rec = self.engine.store.record(ev["record_id"])
        if rec.source_path and self._is_upload(rec.source_path):
            Path(rec.source_path).unlink(missing_ok=True)

    def _clean_uploads(self) -> None:
        """使われていない受け取りファイルを消す。待機列のファイルと、続きから処理できる記録
        （中断・未完了）のファイルは残す。"""
        if not self.uploads.is_dir():
            return
        keep = {os.path.normcase(str(Path(p).resolve())) for p in self.engine.queued_paths()}
        for rec in self.engine.store.records(limit=1_000_000):
            if rec.kind == "file" and rec.status in ("interrupted", "incomplete", "processing", "held") and rec.source_path:
                keep.add(os.path.normcase(str(Path(rec.source_path).resolve())))
        for f in self.uploads.iterdir():
            if f.is_file() and os.path.normcase(str(f.resolve())) not in keep:
                f.unlink(missing_ok=True)

    # --- モデルの取得（別プロセス。通常の処理プロセスはネットワークに接続しない） ---
    def _start_download(self, keys: List[str]) -> None:
        if self._download and self._download.is_alive():
            raise RuntimeError("モデルを取得中です")
        if self.engine.live and self.engine.live.state != "stopped":
            raise RuntimeError("ライブ記録中はモデルを取得できません")
        env = {k: v for k, v in os.environ.items() if not k.startswith("HF_HUB_")}
        env["SOUND_DAIRY_HOME"] = str(self.engine.root)
        env["PYTHONUTF8"] = "1"
        cmd = [sys.executable, "-X", "utf8", "-m", "sound_dairy", "models", "--download", *keys]

        def run():
            self.hub.emit({"type": "download", "line": "取得を開始します: " + (" ".join(keys) or "すべて")})
            try:
                p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True, encoding="utf-8", errors="replace",
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                for line in p.stdout:
                    line = line.rstrip()
                    if line:
                        self.hub.emit({"type": "download", "line": line})
                code = p.wait()
            except OSError as e:
                self.hub.emit({"type": "download", "line": f"起動できません: {e}"})
                code = -1
            self.engine.reset_models()
            self.hub.emit({"type": "download_done", "code": code})

        self._download = threading.Thread(target=run, name="download", daemon=True)
        self._download.start()

    # --- 操作 ---
    def info(self) -> dict:
        portable = portable_home()
        live = self.engine.live
        active = live and live.state != "stopped"
        return {
            "version": __version__, "demo": self.demo, "home": str(self.engine.root),
            "portable": portable is not None and Path(portable) == Path(self.engine.root),
            "directions": [{"value": d, "label": DIRECTION_LABELS[d]} for d in DIRECTIONS],
            "intervals": list(INTERVAL_PRESETS), "recovered": self.engine.recovered,
            "pc_available": self.demo or sys.platform != "darwin",
            "default_mode": "both" if self.demo or sys.platform == "win32" else "mic",
            "live": live.state if active else "stopped",
            "live_record": live.pipeline.record.id if active else None,
            "live_options": {
                "mode": live.pipeline.record.settings["mode"],
                "name": live.pipeline.record.name,
                "muted": dict(live.muted),
                "directions": dict(live.pipeline.directions),
                "elapsed": live.clock.now(),
            } if active else None,
        }

    def command(self, cmd: str, m: dict):
        # ThreadingHTTPServer から到着する開始・停止・再開を機器の開閉まで含めて直列化する。
        if cmd in ("start_live", "pause", "resume", "stop_live", "mute", "set_direction", "app_info"):
            with self._live_lock:
                if self.quit_requested.is_set():
                    raise RuntimeError("終了処理中です")
                return self._command(cmd, m)
        return self._command(cmd, m)

    def _command(self, cmd: str, m: dict):
        if cmd in ("start_live", "pause", "resume", "stop_live", "mute", "set_direction"):
            diag.write(f"操作: {cmd} " + json.dumps({k: v for k, v in m.items() if k not in ("name", "cmd", "id")},
                                                  ensure_ascii=False))
        e = self.engine
        if cmd == "app_info":
            return {**self.info(), "resumed_files": self.resumed_files}
        if cmd == "delete":  # 記録を消したら、残していた受け取りファイルも消す
            rec = e.store.record(m["record_id"])
            out = _dispatch(e, "delete", m)
            if rec.source_path and self._is_upload(rec.source_path):
                Path(rec.source_path).unlink(missing_ok=True)
            return out
        if cmd == "start_live":
            from .live import MODES

            mode = m.get("mode", "both")
            if mode not in MODES:
                raise ValueError(f"入力モードは {', '.join(MODES)} のいずれかです")
            if e.live and e.live.state != "stopped":
                raise RuntimeError("ライブ記録は既に実行中です")
            # モデルの確認 → 記録の作成の順。入力機器はその後に開き、開けなければ記録を止める
            r = _dispatch(e, "start_live", m)
            try:
                self._open_captures(MODES[mode])
            except Exception:
                e.stop_live()
                raise
            return r
        if cmd == "pause":
            e.live.pause()
            self._close_captures()  # 一時停止中は入力機器を解放する（RT-01）
            return None
        if cmd == "resume":
            if e.live and e.live.state == "paused":
                self._close_captures()  # 全入力の切断などによる自動一時停止では機器が残っている
                self._open_captures(e.live.sources)
            return None
        if cmd == "stop_live":
            if not e.live or e.live.state == "stopped":
                raise RuntimeError("ライブ記録は実行されていません")
            self._close_captures()
            return e.stop_live()
        if cmd == "devices":
            if self.demo:
                return {"mic": ["デモ音声"], "pc": ["デモ音声"]}
            from .capture import list_devices

            return list_devices()
        if cmd == "add_file":
            path = m.get("path", "")
            if not self._is_upload(path):
                raise ValueError("画面から受け取ったファイルだけを処理できます")
            try:
                return _dispatch(e, "add_file", m)
            except Exception:
                Path(path).unlink(missing_ok=True)  # 対応外・破損のファイルは残さない
                raise
        if cmd == "import_state":
            from .startup import autostart_enabled

            return {**self.importer.state(), "autostart": autostart_enabled()}
        if cmd == "import_answer":
            return self.importer.answer(m["device"], m["choice"])
        if cmd == "import_forget":
            return self.importer.forget(m["device"])
        if cmd == "import_rescan":
            return self.importer.rescan()
        if cmd == "set_autostart":
            from .startup import autostart_enabled, set_autostart

            set_autostart(bool(m.get("on")))
            return autostart_enabled()
        if cmd == "regroup_speakers":
            path = m.get("path") or None  # 省略時は記録したときの場所のファイル
            if path is not None and not self._is_upload(path):
                raise ValueError("画面から受け取ったファイルだけを処理できます")

            def cleanup():
                if path is not None:
                    Path(path).unlink(missing_ok=True)

            try:
                return e.regroup_speakers(m["record_id"], int(m.get("speakers") or 0),
                                          int(m.get("max_speakers") or 0), path, on_done=cleanup)
            except Exception:
                cleanup()
                raise
        if cmd in ("remove_queued", "cancel_file"):
            removed = _dispatch(e, cmd, m)  # 取り消した受け取りファイルは残さない
            for path in ([removed] if isinstance(removed, str) else removed or []):
                if self._is_upload(path):
                    Path(path).unlink(missing_ok=True)
            return None
        if cmd == "models_download":
            from .models import is_installed, model_specs

            keys = m.get("keys") or [s.key for s in model_specs(e.settings) if not is_installed(e.settings, s)]
            if not keys:
                return []
            self._start_download(keys)
            return keys
        if cmd == "pick_folder":
            if self.demo:
                raise RuntimeError("デモモードではフォルダーを選べません。場所を直接入力してください")
            return pick_folder(m.get("initial") or "", m.get("title") or "フォルダーを選んでください")
        if cmd == "open_folder":
            if m.get("record_id"):
                folder = Path(e.store.record(m["record_id"]).folder)
            elif m.get("which") == "records":
                folder = e.settings.records_path()
                folder.mkdir(parents=True, exist_ok=True)
            else:
                folder = Path(e.root)
            if not folder.is_dir():
                raise FileNotFoundError(f"フォルダーがありません: {folder}")
            if not self.demo:
                if sys.platform == "win32":
                    os.startfile(str(folder))  # noqa: S606  記録のフォルダーだけを開く
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", str(folder)])
                else:
                    subprocess.Popen(["xdg-open", str(folder)])
            return str(folder)
        if cmd == "quit":
            self.quit_requested.set()
            return None
        if cmd in PASS_THROUGH:
            return _dispatch(e, cmd, m)
        raise ValueError(f"不明なコマンド: {cmd}")

    def close(self) -> None:
        self.quit_requested.set()
        self.importer.stop()
        with self._live_lock:
            self._close_captures()
            self.engine.close()


def pick_folder(initial: str = "", title: str = "フォルダーを選んでください") -> Optional[str]:
    """Windows のフォルダー選択画面を開き、選んだフォルダーを返す（キャンセルは None）。

    ブラウザからは PC のフォルダーの場所が分からないため、エンジン側で Windows 標準の画面を開く
    （ほかのプログラムは起動しない）。画面は、いま手前にある画面のウインドウの上に出す。"""
    if sys.platform != "win32":
        raise RuntimeError("フォルダーの選択画面は Windows でだけ使えます。場所を直接入力してください")
    import ctypes
    from ctypes import wintypes

    BIF_RETURNONLYFSDIRS, BIF_EDITBOX, BIF_NEWDIALOGSTYLE = 0x0001, 0x0010, 0x0040
    BFFM_INITIALIZED, BFFM_SETSELECTIONW = 1, 0x0467
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HWND, wintypes.UINT, wintypes.LPARAM, wintypes.LPARAM)

    class BROWSEINFOW(ctypes.Structure):
        _fields_ = [("hwndOwner", wintypes.HWND), ("pidlRoot", ctypes.c_void_p),
                    ("pszDisplayName", wintypes.LPWSTR), ("lpszTitle", wintypes.LPCWSTR),
                    ("ulFlags", wintypes.UINT), ("lpfn", callback_type), ("lParam", wintypes.LPARAM),
                    ("iImage", ctypes.c_int)]

    shell32, ole32, user32 = ctypes.windll.shell32, ctypes.windll.ole32, ctypes.windll.user32
    shell32.SHBrowseForFolderW.restype = ctypes.c_void_p
    shell32.SHBrowseForFolderW.argtypes = [ctypes.POINTER(BROWSEINFOW)]
    shell32.SHGetPathFromIDListW.argtypes = [ctypes.c_void_p, wintypes.LPWSTR]
    shell32.SHGetPathFromIDListW.restype = wintypes.BOOL
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = wintypes.LPARAM

    start = ctypes.create_unicode_buffer(initial) if initial and Path(initial).is_dir() else None

    def on_event(hwnd, msg, lparam, data):
        if msg == BFFM_INITIALIZED and start is not None:
            user32.SendMessageW(hwnd, BFFM_SETSELECTIONW, 1, ctypes.cast(start, ctypes.c_void_p).value)
        return 0

    callback = callback_type(on_event)
    display = ctypes.create_unicode_buffer(260)
    info = BROWSEINFOW(hwndOwner=user32.GetForegroundWindow(), pidlRoot=None, pszDisplayName=display,
                       lpszTitle=title, ulFlags=BIF_RETURNONLYFSDIRS | BIF_EDITBOX | BIF_NEWDIALOGSTYLE,
                       lpfn=callback, lParam=0, iImage=0)
    hr = ole32.CoInitializeEx(None, 0x2)  # 選択画面は COM（シングルスレッド）を使う
    try:
        pidl = shell32.SHBrowseForFolderW(ctypes.byref(info))
        if not pidl:
            return None
        try:
            buf = ctypes.create_unicode_buffer(32768)
            if not shell32.SHGetPathFromIDListW(pidl, buf) or not buf.value:
                raise RuntimeError("選んだ場所はフォルダーとして使えません（PC 内やネットワーク上のフォルダーを選んでください）")
            return buf.value
        finally:
            ole32.CoTaskMemFree(pidl)
    finally:
        if hr in (0, 1):
            ole32.CoUninitialize()


def _static(name: str) -> bytes:
    return resources.files("sound_dairy").joinpath("web", name).read_bytes()


def _peer_closed(sock) -> bool:
    """相手（画面）が接続を閉じたか。イベントの接続では画面から何も送られてこないので、
    読めるのに 0 バイトなら閉じられている。"""
    try:
        readable, _, _ = select.select([sock], [], [], 0)
        if not readable:
            return False
        return sock.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


def make_handler(app: WebApp, token: str, allowed_hosts: set):
    class Handler(BaseHTTPRequestHandler):
        server_version = "LocalTranscript"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # 操作内容（記録名など）を端末に出さない
            pass

        # --- 共通 ---
        def _send(self, status: int, body: bytes, ctype: str, extra: Optional[dict] = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", CSP)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, obj) -> None:
            if status >= 400:
                self.close_connection = True  # 読まずに断った本文が次の要求に混ざらないよう接続を閉じる
            self._send(status, json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            if self.headers.get("Host", "") not in allowed_hosts:
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "この PC の画面からだけ接続できます"})
                return False
            origin = self.headers.get("Origin")
            if origin and urlsplit(origin).netloc not in allowed_hosts:
                self._json(HTTPStatus.FORBIDDEN, {"ok": False, "error": "ほかのサイトからは操作できません"})
                return False
            return True

        def _token_ok(self, given: Optional[str]) -> bool:
            if not given or not hmac.compare_digest(given, token):
                self._json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "起動時に表示されたアドレスから開き直してください"})
                return False
            return True

        # --- GET ---
        def do_GET(self):  # noqa: N802
            if not self._host_ok():
                return
            url = urlsplit(self.path)
            if url.path in STATIC:
                name, ctype = STATIC[url.path]
                self._send(HTTPStatus.OK, _static(name), ctype)
                return
            if url.path == "/api/events":
                if self._token_ok(parse_qs(url.query).get("token", [None])[0]):
                    self._events()
                return
            self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "見つかりません"})

        def _events(self) -> None:
            q = app.hub.subscribe()
            try:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                self.wfile.write(b"retry: 2000\n\n")
                self.wfile.flush()
                idle = 0.0
                while not app.quit_requested.is_set():
                    try:
                        data = q.get(timeout=1.0)
                        self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
                        idle = 0.0
                    except queue.Empty:
                        # 画面が閉じられたことにすぐ気づくよう、接続が切れていないか毎秒確かめる
                        if _peer_closed(self.connection):
                            break
                        idle += 1.0
                        if idle < 10:
                            continue
                        self.wfile.write(b": keep-alive\n\n")
                        idle = 0.0
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                app.hub.unsubscribe(q)
                self.close_connection = True

        # --- POST ---
        def do_POST(self):  # noqa: N802
            if not self._host_ok() or not self._token_ok(self.headers.get("X-Token")):
                return
            url = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            try:
                if url.path == "/api/cmd":
                    if not self.headers.get("Content-Type", "").startswith("application/json"):
                        raise ValueError("JSON で送ってください")
                    msg = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
                    result = app.command(str(msg.get("cmd", "")), msg)
                    self._json(HTTPStatus.OK, {"ok": True, "result": result})
                    return
                if url.path == "/api/upload":
                    qs = parse_qs(url.query)
                    name = qs.get("name", ["audio"])[0]
                    path = app.save_upload(name, self.rfile, length)
                    try:  # 元のファイルの更新日時（ミリ秒）を付け直す。録音日時の推定に使う
                        mtime = int(qs.get("mtime", ["0"])[0]) / 1000
                        if mtime > 0:
                            os.utime(path, (mtime, mtime))
                    except (ValueError, OSError, OverflowError):
                        pass
                    self._json(HTTPStatus.OK, {"ok": True, "result": {"path": str(path)}})
                    return
                self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "見つかりません"})
            except Exception as e:  # noqa: BLE001  画面に理由を表示する
                self.close_connection = True
                self._json(HTTPStatus.OK, {"ok": False, "error": str(e) or type(e).__name__})

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # 画面のタブを閉じた・再読み込みしたときの切断は正常（端末にエラーを出さない）
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


class WebServer:
    def __init__(self, app: WebApp, port: int = DEFAULT_PORT, host: str = "127.0.0.1"):
        self.app = app
        self.token = secrets.token_urlsafe(24)
        try:
            self.httpd = _Server((host, port), None)
        except OSError:
            self.httpd = _Server((host, 0), None)  # 使用中なら空いている番号
        self.port = self.httpd.server_address[1]
        hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
        self.httpd.RequestHandlerClass = make_handler(app, self.token, hosts)
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="web", daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/#token={self.token}"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def run(engine_factory, demo: bool = False, port: int = DEFAULT_PORT, open_browser: bool = True,
        log=print, window: str = "app") -> int:
    """``window``: "app" は専用ウインドウ（Edge / Chrome のアプリモード、なければ普通のブラウザ）、
    "tab" は普段のブラウザのタブで開く。"""
    disable_console_quick_edit()  # 黒いウィンドウのクリックで処理が止まらないようにする
    install_warning_hook()
    from .startup import SingleInstance

    single = SingleInstance(app_root())
    if not single.acquire():
        url = single.running_url()
        log("Local Transcript は既に起動しています。" + ("その画面を開きます。" if url and open_browser else ""))
        if url and open_browser:
            _open_running(url, app_root() / "browser", window)
        return 0
    try:
        return _run(engine_factory, demo, port, open_browser, log, window, single)
    finally:
        single.release()


def _open_running(url: str, profile: Path, window: str) -> None:
    """既に動いているアプリの画面を開く（2 つ目の起動）。"""
    import subprocess

    from .appwindow import app_command, find_app_browser

    browser = find_app_browser() if window == "app" else None
    if browser is not None:
        try:
            subprocess.Popen(app_command(browser, url, profile, False))
            return
        except OSError as e:
            diag.write(f"専用ウインドウを開けません: {e}")
    webbrowser.open(url)


def _run(engine_factory, demo: bool, port: int, open_browser: bool, log, window: str, single) -> int:
    app = WebApp(engine_factory, demo=demo)
    try:
        diag.configure(app.engine.root / "logs")
        s = app.engine.settings
        diag.write(f"Local Transcript {__version__}（{sys.platform}、Python {sys.version.split()[0]}、"
                   f"CPU {os.cpu_count()} スレッド）日本語の認識 {s.ja_asr}" + ("（デモ）" if demo else ""))
    except OSError:
        pass
    server = WebServer(app, port)
    server.start()
    single.publish(server.url)
    log(f"Local Transcript {__version__} を起動しました" + ("（デモモード）" if demo else ""))
    log(f"データの保存先: {app.engine.root}")
    log("")
    app_window = None
    if open_browser and window == "app":
        from .appwindow import AppWindow

        def closed():
            log("画面のウインドウが閉じられました。")
            app.quit_requested.set()

        def window_log(m):  # 開き方の記録（うまく開かないときの手がかり）。診断ログにも残す
            diag.write(m)
            log(f"  [{m}]")

        def fallback():
            log("専用のウインドウが開かなかったため、既定のブラウザで開きます。")
            webbrowser.open(server.url)

        app_window = AppWindow(server.url, app.engine.root / "browser", closed, clients=app.hub.clients,
                               busy=app.busy, fallback=fallback, log=window_log)
        if not app_window.open():
            app_window = None
    if app_window:
        log("専用のウインドウで画面を開いています。開かない場合は次のアドレスをブラウザで開いてください:")
    else:
        log("ブラウザで次のアドレスを開いています。開かない場合はコピーして開いてください:")
    log(f"  {server.url}")
    log("")
    if app_window:
        log("終了するには、画面のウインドウを閉じるか、右上の「終了」を押してください。")
    else:
        log("終了するには、画面右上の「終了」を押すか、このウィンドウを閉じてください。")
    if open_browser and not app_window:
        webbrowser.open(server.url)
    try:
        while not app.quit_requested.wait(0.5):
            pass
    except KeyboardInterrupt:
        pass
    if app_window:
        app_window.ending()
    log("終了しています（記録中なら保存してから終わります）…")
    server.stop()
    app.close()
    if app_window:
        app_window.close()
    return 0


__all__ = ["WebApp", "WebServer", "EventHub", "DemoCapture", "run", "app_root"]
