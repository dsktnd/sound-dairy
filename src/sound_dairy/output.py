"""区間ファイル・全文の書き出し（OUT-01, OUT-02）。

出力は一時ファイルに書き、成功後に置き換える。内容は常に内部履歴から作り直すため、
遅れて届いた確定訳や再翻訳の結果も同じ手順で反映できる。
"""

from __future__ import annotations

import functools
import json
import os
import re
import tempfile
import threading
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from .settings import SOURCE_LABELS
from .store import Record, Store

SUMMARY_KEYS = ("要点", "決定事項", "対応事項", "未決事項")


def fmt_pos(t: float) -> str:
    t = max(0, int(t))
    return f"{t // 3600:02d}:{t % 3600 // 60:02d}:{t % 60:02d}"


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def record_folder_name(start: datetime, record_id: str) -> str:
    return f"{start:%Y%m%d_%H%M%S}_{record_id[:8]}"


def dated_folder(base: Path, start: datetime, record_id: str) -> Path:
    """記録のフォルダー: 保存先\\録音した日\\開始日時_ID。"""
    return Path(base) / f"{start:%Y-%m-%d}" / record_folder_name(start, record_id)


def is_day_folder(path: Path) -> bool:
    return re.fullmatch(r"\d{4}-\d{2}-\d{2}", Path(path).name) is not None


def speaker_label(rec: Record, u) -> str:
    """発話の話し手の表示名。話者分離をしていれば「話者1」（名前を付けていればその名前）、なければ入力元。"""
    try:
        sp = u["speaker"]
    except (KeyError, IndexError):
        sp = None
    if sp:
        from .diarize import speaker_name

        return speaker_name(sp, rec.settings.get("speaker_names"))
    return SOURCE_LABELS.get(u["source"], u["source"])


def _locked(fn):
    @functools.wraps(fn)
    def run(self, *args, **kw):
        with self.lock:
            return fn(self, *args, **kw)
    return run


class RecordWriter:
    def __init__(self, store: Store):
        self.store = store
        self.lock = threading.RLock()  # 書き出しとフォルダーの移動が重ならないようにする

    def move(self, record_id: str, dest: Path) -> None:
        """記録のフォルダーを移し、履歴の場所も直す。できなければ元のまま。"""
        dest = Path(dest)
        with self.lock:
            src = Path(self.store.record(record_id).folder)
            if dest.exists():
                raise FileExistsError(f"移動先が既にあります: {dest}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.rename(src, dest)
            except OSError:
                self.remove_empty_day(dest.parent)
                raise
            try:
                self.store.update_record(record_id, folder=str(dest))
            except Exception:
                os.rename(dest, src)
                raise
            self.remove_empty_day(src.parent)

    @staticmethod
    def remove_empty_day(folder: Path) -> None:
        """空になった日付のフォルダーを消す（ほかのファイルがあれば残る）。"""
        if is_day_folder(folder):
            try:
                Path(folder).rmdir()
            except OSError:
                pass

    # --- 表示用の時刻 ---
    @staticmethod
    def time_label(rec: Record, u) -> str:
        """実際の時刻（ライブと、録音日時が分かったファイル）。分からなければ元音声の再生位置。"""
        if u["wall_start"]:
            return datetime.fromisoformat(u["wall_start"]).strftime("%H:%M:%S")
        return fmt_pos(u["t_start"])

    @staticmethod
    def section_range(rec: Record, t0: float, t1: float) -> str:
        w0, w1 = rec.wall_for(t0), rec.wall_for(t1)
        if w0 and w1:
            span = f"{w0:%Y-%m-%d}　{w0:%H:%M}～{w1:%H:%M}"
            # ファイルは元音声で探せるよう再生位置も添える
            return span if rec.kind == "live" else f"{span}（再生位置 {fmt_pos(t0)}～{fmt_pos(t1)}）"
        return f"{fmt_pos(t0)}～{fmt_pos(t1)}"

    def header(self, rec: Record, idx: int, t0: float, t1: float, suffix: str = "") -> str:
        return f"{rec.name}　｜　区間 {idx:02d}{suffix}　｜　{self.section_range(rec, t0, t1)}"

    def files_for(self, rec: Record) -> List[Path]:
        folder = Path(rec.folder)
        return sorted(folder.glob("*")) if folder.exists() else []

    # --- 区間 ---
    @_locked
    def write_section(self, record_id: str, idx: int) -> List[Path]:
        rec = self.store.record(record_id)
        sec = self.store.section(record_id, idx)
        utts = self.store.utterances(record_id, idx)
        if sec is None or not utts:
            return []  # 発話のない区間は空のファイルを作らない
        folder = Path(rec.folder)
        head = self.header(rec, idx, sec["t_start"], sec["t_end"])
        lines = [head, ""]
        for u in utts:
            lines.append(
                f'<a id="u-{u["id"][:12]}"></a>[{self.time_label(rec, u)}] '
                f'{speaker_label(rec, u)}　{u["text"]}'
            )
            lines.append("")
        written = [folder / f"{idx:03d}_transcript.md"]
        atomic_write(written[0], "\n".join(lines))

        if any(u["tr_status"] for u in utts):
            bl = [head, ""]
            for u in utts:
                mark = "［言語要確認］" if u["lang_uncertain"] else ""
                bl.append(
                    f'[{self.time_label(rec, u)}] {speaker_label(rec, u)}　'
                    f'{mark}{u["text"]}  '
                )
                if u["tr_status"] == "ok":
                    bl.append(f"　→ {u['tr_text']}")
                elif u["tr_status"] == "failed":
                    bl.append("　→ （翻訳失敗・再試行待ち）")
                elif u["tr_status"] == "pending":
                    bl.append("　→ （翻訳待ち）")
                else:
                    bl.append("　→ （翻訳対象外）")
                bl.append("")
            path = folder / f"{idx:03d}_bilingual.md"
            atomic_write(path, "\n".join(bl))
            written.append(path)
        return written

    @_locked
    def write_summary(self, record_id: str, idx: int) -> Optional[Path]:
        rec = self.store.record(record_id)
        sec = self.store.section(record_id, idx)
        if sec is None or not sec["summary_json"]:
            return None
        summary = json.loads(sec["summary_json"])
        utts = self.store.utterances(record_id, idx)
        by_label = {}
        for u in utts:
            by_label.setdefault(self.time_label(rec, u), u["id"][:12])
        transcript = f"{idx:03d}_transcript.md"
        lines = [f"# {self.header(rec, idx, sec['t_start'], sec['t_end'], ' 要約')}", "",
                 "> AI生成・要確認。時刻を押すと対応する本文に移動します。", ""]
        for key in SUMMARY_KEYS:
            lines.append(f"## {key}")
            items = summary.get(key) or []
            if not items:
                lines.append("- なし")
            for it in items:
                refs = [f"[{t}]({transcript}#u-{by_label[t]})" for t in it.get("times", []) if t in by_label]
                lines.append(f"- {it['text']}" + (f"（{'、'.join(refs)}）" if refs else ""))
            lines.append("")
        path = Path(rec.folder) / f"{idx:03d}_summary.md"
        atomic_write(path, "\n".join(lines))
        return path

    # --- 全文 ---
    @_locked
    def write_full(self, record_id: str) -> Path:
        rec = self.store.record(record_id)
        lines = [rec.name, ""]
        notes = {s["idx"]: s["note"] for s in self.store.sections(record_id)}
        current = None
        for u in self.store.utterances(record_id):
            if u["section"] != current:
                current = u["section"]
                lines.append(f"--- 区間 {current:02d} ---")
            lines.append(f'[{self.time_label(rec, u)}] {speaker_label(rec, u)}　{u["text"]}')
        if current is None:
            lines.append("（発話が検出されませんでした）" if not notes else "（確定した発話はありません）")
        path = Path(rec.folder) / "full.txt"
        atomic_write(path, "\n".join(lines) + "\n")
        return path

    @_locked
    def rewrite_all(self, record_id: str) -> List[Path]:
        """再出力（UI-03）。"""
        out: List[Path] = []
        for s in self.store.sections(record_id):
            out += self.write_section(record_id, s["idx"])
            p = self.write_summary(record_id, s["idx"])
            if p:
                out.append(p)
        out.append(self.write_full(record_id))
        return out
