"""外部デバイス（録音機・USB メモリ・SD カード）からの自動取り込み。

デバイスがつながったら、決まった名前の録音だけを探し、まだ処理していないものを PC へコピーして
文字起こしの待機列に入れる。デバイスの中のファイルは読むだけで、書き換えも削除もしない。
- 初めてのデバイスは、録音が見つかったときに取り込んでよいかを一度だけ確認する
- 処理済みかどうかは、名前と大きさ（履歴の store.imports）と、これまでの記録の元のファイル名で見分ける
- コピー先は「記録の保存先\\録音した日\\録音」。途中で抜いたら、次につないだときに残りから続ける
"""

from __future__ import annotations

import fnmatch
import os
import re
import shutil
import sys
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .audio_io import UnsupportedAudio
from .diag import diag
from .recdate import from_filename

DEFAULT_PATTERN = "TX*_MIC*_orig.wav"
AUDIO_FOLDER = "録音"
MAX_DEPTH = 6
CHUNK = 4 * 1024 * 1024
KEEP_FREE = 1024 ** 3  # コピー後も残す空き容量
RETRIES = 3
_UPLOAD_PREFIX = re.compile(r"^[0-9a-f]{8}_")


@dataclass(frozen=True)
class Drive:
    root: str
    id: str
    label: str
    removable: bool = True


@dataclass(frozen=True)
class Found:
    path: Path
    size: int
    start: datetime  # 録音の開始（ファイル名。なければ更新日時）

    @property
    def key(self) -> str:
        return f"{self.path.name.lower()}|{self.size}"


class Cancelled(Exception):
    pass


def list_drives() -> List[Drive]:
    """いま使えるドライブ（Windows のみ）。空のカードリーダーなど、読めないものは含めない。"""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    k32.GetVolumeInformationW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD,
                                          ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
                                          ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR, wintypes.DWORD]
    old = wintypes.DWORD()
    k32.SetThreadErrorMode(1, ctypes.byref(old))  # 「ディスクを挿入してください」の画面を出さない
    try:
        out = []
        mask = k32.GetLogicalDrives()
        for i in range(26):
            root = f"{chr(65 + i)}:\\"
            kind = k32.GetDriveTypeW(root) if mask >> i & 1 else 0
            if kind not in (2, 3):  # 2: 取り外し可能、3: 固定（外付けの HDD・SSD もこれになる）
                continue
            name, serial = ctypes.create_unicode_buffer(261), wintypes.DWORD()
            if not k32.GetVolumeInformationW(root, name, 261, ctypes.byref(serial), None, None, None, 0):
                continue
            out.append(Drive(root, f"{serial.value:08X}" if serial.value else f"{name.value}@{root}",
                             name.value or "リムーバブル ディスク", kind == 2))
        return out
    finally:
        k32.SetThreadErrorMode(old.value, None)


def patterns(text: str) -> List[str]:
    return [p.strip().lower() for p in re.split(r"[\n;]", text or "") if p.strip()]


def scan(root: Path, pattern: str) -> List[Found]:
    """決まった名前の録音を探す（録音の古い順）。隠しフォルダーとリンクの先は見ない。"""
    pats = patterns(pattern)
    out: List[Found] = []

    def walk(folder: str, depth: int) -> None:
        with os.scandir(folder) as it:
            entries = list(it)
        for e in entries:
            if e.name.startswith((".", "$")) or e.name == "System Volume Information" or e.is_symlink():
                continue
            if e.is_dir(follow_symlinks=False):
                if depth < MAX_DEPTH:
                    try:
                        walk(e.path, depth + 1)
                    except PermissionError:
                        pass
            elif any(fnmatch.fnmatchcase(e.name.lower(), p) for p in pats):
                st = e.stat()
                if st.st_size:
                    out.append(Found(Path(e.path), st.st_size,
                                     from_filename(e.name) or datetime.fromtimestamp(st.st_mtime)))

    walk(str(root), 0)
    return sorted(out, key=lambda f: (f.start, f.path.name))


def copy_file(src: Found, folder: Path, stop: Callable[[], bool], progress: Callable[[int], None]) -> Path:
    """途中のものは .part に書き、大きさを確かめてから正しい名前にする。同じものがあればそれを使う。"""
    dest, n = folder / src.path.name, 2
    while dest.exists():
        if dest.stat().st_size == src.size:
            return dest
        dest = folder / f"{src.path.stem}_{n}{src.path.suffix}"
        n += 1
    folder.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(folder).free < src.size + KEEP_FREE:
        raise RuntimeError("PC の空き容量が足りないため、録音をコピーできません")
    part = dest.with_name(dest.name + ".part")
    try:
        with open(src.path, "rb") as r, open(part, "wb") as w:
            while data := r.read(CHUNK):
                if stop():
                    raise Cancelled()
                w.write(data)
                progress(len(data))
            w.flush()
            os.fsync(w.fileno())
        if part.stat().st_size != src.size:
            raise OSError("コピーした大きさが元と違います")
        st = src.path.stat()
        os.utime(part, (st.st_mtime, st.st_mtime))
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)
    return dest


def speaker_options(value: str) -> dict:
    """設定の「話者」（auto・off・3・max4）を add_file の指定に直す。"""
    v = (value or "auto").strip()
    if v == "off":
        return {"diarize": False}
    if v == "auto":
        return {"diarize": True}
    m = re.fullmatch(r"(max)?(\d{1,2})", v)
    if not m or not 1 <= int(m[2]) <= 20:
        raise ValueError("取り込みの話者は auto / off / 3 / max4 の形で指定してください")
    return {"diarize": True, "max_speakers" if m[1] else "speakers": int(m[2])}


class AutoImporter:
    def __init__(self, engine, emit: Callable[[dict], None], drives: Callable[[], List[Drive]] = list_drives,
                 interval: float = 3.0):
        self.engine, self.emit, self.drives, self.interval = engine, emit, drives, interval
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._handled: set = set()  # このつなぎ方では、もう処理したデバイス（抜くと忘れる）
        self._tries: Dict[str, int] = {}
        self._fixed: Optional[set] = None  # 起動時からある固定ドライブ（内蔵とみなして見ない）
        self._pending: Dict[str, dict] = {}  # 取り込んでよいかの返事待ち
        self._active: Optional[dict] = None
        self._thread: Optional[threading.Thread] = None

    # --- 画面から ---
    @property
    def active(self) -> bool:
        return self._active is not None

    def state(self) -> dict:
        with self._lock:
            return {"pending": [self._public(p) for p in self._pending.values()], "active": self._active,
                    "devices": self.engine.store.import_devices()}

    @staticmethod
    def _public(p: dict) -> dict:
        return {k: p[k] for k in ("device", "label", "root", "count", "bytes", "first", "last")}

    def answer(self, device: str, choice: str) -> None:
        """allow: 取り込む / new_only: 今ある分は飛ばして次の録音から / later: 今回はしない / deny: 今後も聞かない"""
        if choice not in ("allow", "new_only", "later", "deny"):
            raise ValueError("選択が正しくありません")
        with self._lock:
            p = self._pending.pop(device, None)
            if p is None:
                raise ValueError("デバイスが見つかりません（取り外されたか、返事済みです）")
            if choice == "new_only":
                self.engine.store.mark_imported([(f.key, f.path.name, "skipped") for f in p["files"]], device)
            if choice != "later":
                self.engine.store.set_import_device(device, p["label"], choice != "deny")
            if choice in ("later", "deny"):
                self._handled.add(device)
        self._wake.set()

    def forget(self, device: str) -> None:
        """デバイスの許可・拒否を取り消す（次から、もう一度確認する）。"""
        self.engine.store.forget_import_device(device)
        self.rescan()

    def rescan(self) -> None:
        with self._lock:
            self._handled.clear()
            self._tries.clear()
            self._pending.clear()
        self._wake.set()

    # --- 見張り ---
    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="auto-import", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.check()
            except Exception as e:  # noqa: BLE001  見張りは止めない
                diag.error(f"外部デバイスの確認に失敗: {type(e).__name__}: {e}")
            self._wake.wait(self.interval)
            self._wake.clear()

    def check(self) -> None:
        """つながっているデバイスを 1 回確認し、必要なら取り込む。"""
        if not self.engine.settings.auto_import:
            with self._lock:
                self._pending.clear()
                self._handled.clear()
                self._fixed = None
            return
        now = self.drives()
        if self._fixed is None:
            self._fixed = {d.id for d in now if not d.removable}
        now = [d for d in now if d.removable or d.id not in self._fixed]
        ids = {d.id for d in now}
        with self._lock:
            gone = [i for i in self._pending if i not in ids]
            for i in gone:
                del self._pending[i]
            self._handled &= ids
            self._tries = {k: v for k, v in self._tries.items() if k in ids}
            todo = [d for d in now if d.id not in self._handled and d.id not in self._pending]
        for i in gone:
            self.emit({"type": "import", "status": "removed", "device": i})
        for d in todo:
            if self._stop.is_set():
                return
            try:
                self._handle(d)
                self._tries.pop(d.id, None)
            except Cancelled:
                return
            except Exception as e:  # noqa: BLE001  1 台の失敗でほかを止めない
                diag.error(f"取り込みに失敗: {type(e).__name__}: {e}")
                n = self._tries[d.id] = self._tries.get(d.id, 0) + 1
                lost = isinstance(e, OSError)  # 取り外し・読み取りの失敗。つないだままなら少し待ってやり直す
                if not lost or n >= RETRIES:
                    self._handled.add(d.id)
                self.emit({"type": "import", "status": "failed", "device": d.id, "label": d.label,
                           "message": "デバイスを読めなくなりました。つなぎ直すと残りから続けます" if lost else str(e)})
            finally:
                self._active = None

    def _new_files(self, d: Drive) -> tuple:
        files = scan(Path(d.root), self.engine.settings.import_pattern)
        if not files:
            return [], 0
        seen = self.engine.store.imported_keys()
        names = set()
        for rec in self.engine.store.records(limit=1_000_000):
            if rec.source_path:
                p = Path(rec.source_path)
                names.add((_UPLOAD_PREFIX.sub("", p.name) if p.parent.name == "uploads" else p.name).lower())
        new, keys = [], set()
        for f in files:
            if f.key not in seen and f.path.name.lower() not in names and f.key not in keys:
                new.append(f)
                keys.add(f.key)
        return new, len(files)

    def _handle(self, d: Drive) -> None:
        store = self.engine.store
        rule = store.import_device(d.id)
        if rule is False:
            self._handled.add(d.id)
            return
        new, total = self._new_files(d)
        if not new:
            self._handled.add(d.id)
            if rule and total:
                self.emit({"type": "import", "status": "none", "device": d.id, "label": d.label, "skipped": total})
            return
        info = {"device": d.id, "label": d.label, "root": d.root, "count": len(new),
                "bytes": sum(f.size for f in new), "first": new[0].start.isoformat(timespec="seconds"),
                "last": new[-1].start.isoformat(timespec="seconds"), "files": new}
        if rule is None:
            with self._lock:
                self._pending[d.id] = info
            self.emit({"type": "import", "status": "ask", **self._public(info)})
            return
        self._import(d, info)

    def _import(self, d: Drive, info: dict) -> None:
        s = self.engine.settings
        opts = speaker_options(s.import_speakers)
        self.engine.check_models([s.file_direction])  # モデルがなければ、コピーの前に知らせる
        done_bytes, last = 0, -1
        self._active = {**self._public(info), "index": 0, "percent": 0, "name": ""}
        added, bad = 0, 0

        def progress(n: int) -> None:
            nonlocal done_bytes, last
            done_bytes += n
            pct = int(done_bytes / info["bytes"] * 100)
            if pct != last:
                last = pct
                self._active = {**self._active, "percent": pct}
                self.emit({"type": "import", "status": "copying", **self._active})

        for i, f in enumerate(info["files"], 1):
            if self._stop.is_set():
                raise Cancelled()
            self._active = {**self._active, "index": i, "name": f.path.name}
            before = done_bytes
            folder = s.records_path() / f"{f.start:%Y-%m-%d}" / AUDIO_FOLDER
            dest = copy_file(f, folder, self._stop.is_set, progress)
            progress(before + f.size - done_bytes)  # 既にコピー済みだった分
            try:
                self.engine.add_file(str(dest), **opts)
                status, added = "queued", added + 1
            except UnsupportedAudio as e:  # 壊れた録音は飛ばす。つなぐたびに試さない
                diag.error(f"取り込んだ録音を読めません: {e}")
                status, bad = "failed", bad + 1
            self.engine.store.mark_imported([(f.key, f.path.name, status)], d.id)
        self._handled.add(d.id)
        self.emit({"type": "import", "status": "done", "device": d.id, "label": d.label, "count": added, "bad": bad})
