"""録音ファイルが「いつ録音されたか」を調べる。

次の順に探し、最初に見つかったものを録音の開始日時とする。
1. ファイル名の日時（「TX02_MIC016_20261221_080125_orig.wav」「20241215_143000.m4a」
   「2024-12-15 14.30.00.mp3」「241215_1430.mp3」など）。録音機が付ける名前は録音の開始時刻なので最優先
2. ファイル内の記録（M4A の作成日時、iPhone のボイスメモの録音日時、WAV の BWF 情報など）
3. ファイルの更新日時（録音を終えた時刻とみなし、録音の長さだけ戻す。推定）
どれも誤ることがあるので、履歴の画面で直せるようにしている。
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

SOURCES = {
    "metadata": "ファイル内の記録",
    "filename": "ファイル名",
    "mtime": "ファイルの更新日時から推定",
    "manual": "手入力",
}

# 録音ファイルに入っている日時の項目（FFmpeg の呼び名）。前ほど信頼できる
META_KEYS = ("com.apple.quicktime.creationdate", "creation_time", "date")

_FULL = re.compile(  # 2024-12-15 14.30.00 / 20241215_143000 / 2024_12_15-1430
    r"(?<!\d)(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})[ _T.-]?(\d{2})[-_.:h]?(\d{2})(?:[-_.:m]?(\d{2}))?(?!\d)")
_SHORT = re.compile(  # 241215_1430（IC レコーダーに多い）
    r"(?<!\d)(\d{2})(\d{2})(\d{2})[ _-](\d{2})(\d{2})(\d{2})?(?!\d)")
_UPLOAD_PREFIX = re.compile(r"^[0-9a-f]{8}_")


@dataclass
class RecordingTime:
    start: datetime  # この PC の時刻（タイムゾーンなし）
    source: str  # SOURCES のキー

    @property
    def label(self) -> str:
        return SOURCES.get(self.source, self.source)

    @property
    def estimated(self) -> bool:
        return self.source == "mtime"

    def as_dict(self) -> dict:
        return {"start": self.start.isoformat(timespec="seconds"), "source": self.source,
                "label": self.label, "estimated": self.estimated}


def _plausible(dt: datetime, now: Optional[datetime] = None) -> bool:
    now = now or datetime.now()
    return datetime(2000, 1, 1) <= dt <= now + timedelta(days=1)


def _local(dt: datetime) -> datetime:
    """タイムゾーン付きならこの PC の時刻に直す。なしならそのまま（この PC の時刻とみなす）。"""
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)
    return dt.replace(microsecond=0)


def parse_meta_time(value: str) -> Optional[datetime]:
    """ファイル内の日時の文字列を読む。日付だけ・年だけのものは使わない（時刻が分からない）。"""
    v = (value or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", v):
        return None
    v = v.replace(" ", "T", 1)
    if v.endswith("Z"):
        v = v[:-1] + "+00:00"
    v = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", v)  # +0900 → +09:00
    v = re.sub(r"(\.\d{6})\d+", r"\1", v)  # 小数秒は 6 桁まで
    try:
        return _local(datetime.fromisoformat(v))
    except ValueError:
        return None


def from_metadata(meta: dict, now: Optional[datetime] = None) -> Optional[datetime]:
    low = {str(k).lower(): str(v) for k, v in (meta or {}).items()}
    for key in META_KEYS:
        dt = parse_meta_time(low.get(key, ""))
        if dt and _plausible(dt, now):
            return dt
    return None


def from_filename(name: str, now: Optional[datetime] = None, upload: bool = False) -> Optional[datetime]:
    """``upload``: 画面から受け取ったファイル（名前の頭に「8 桁の英数字_」が付いている）。"""
    stem = Path(name).stem
    if upload:
        stem = _UPLOAD_PREFIX.sub("", stem, count=1)
    for rx, short in ((_FULL, False), (_SHORT, True)):
        for m in rx.finditer(stem):
            y, mo, d, h, mi, s = m.groups()
            try:
                dt = datetime(int(y) + (2000 if short else 0), int(mo), int(d), int(h), int(mi), int(s or 0))
            except ValueError:
                continue
            if _plausible(dt, now):
                return dt
    return None


def read_metadata(path: Path) -> dict:
    """ファイル内の日時の項目（コンテナと音声トラック）。読めなければ空。"""
    try:
        import av

        with av.open(str(path), mode="r") as c:
            meta = dict(c.metadata or {})
            if c.streams.audio:
                for k, v in (c.streams.audio[0].metadata or {}).items():
                    meta.setdefault(k, v)
            return meta
    except Exception:  # noqa: BLE001  日時が分からないだけで、処理は続ける
        return {}


def recording_time(path: Path, duration: float, name: Optional[str] = None,
                   meta: Optional[dict] = None, now: Optional[datetime] = None) -> Optional[RecordingTime]:
    """録音の開始日時。``name`` は元のファイル名（受け取ったファイルは名前が変わるため）。"""
    path = Path(path)
    dt = from_filename(name or path.name, now, upload=name is None and path.parent.name == "uploads")
    if dt:
        return RecordingTime(dt, "filename")
    dt = from_metadata(read_metadata(path) if meta is None else meta, now)
    if dt:
        return RecordingTime(dt, "metadata")
    try:
        end = datetime.fromtimestamp(os.stat(path).st_mtime).replace(microsecond=0)
    except OSError:
        return None
    start = end - timedelta(seconds=round(max(0.0, duration or 0.0)))
    if _plausible(start, now):
        return RecordingTime(start, "mtime")
    return None


__all__ = ["RecordingTime", "recording_time", "from_filename", "from_metadata", "parse_meta_time", "SOURCES"]
