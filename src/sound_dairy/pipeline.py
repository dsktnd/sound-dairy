"""1 件の記録の処理（ライブ・ファイル共通）。

確定チャンク → 文字起こし → 内部履歴に保存 → 翻訳 → 区間を閉じてファイル出力 → 要約の待ち行列へ。
暫定チャンクは画面表示のためだけに処理し、保存しない（RT-03）。
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from typing import Callable, Dict, Optional

from .asr import Transcriber
from .output import RecordWriter
from .settings import SOURCE_LABELS, other_language, parse_direction
from .store import Record, Store
from .textfix import TextRules
from .translate import Translator
from .vad import Chunk

_SENTENCE_END = ("。", "？", "！", ".", "?", "!")


@dataclass
class TranslateJob:
    key: str
    source: str
    text: str
    src: str
    tgt: str
    revision: int
    final: bool
    record_id: str = ""
    section: int = 0


def section_index(t: float, interval: float) -> int:
    """発話の開始時刻が属する区間（1 始まり）。境界ちょうどは次の区間。"""
    return int(max(0.0, t) // interval) + 1


def last_section_index(t_stop: float, interval: float) -> int:
    """停止時刻までに存在する区間数。境界ちょうどで止めた場合は空の区間を足さない。"""
    if t_stop <= 0:
        return 0
    return max(1, math.ceil(t_stop / interval - 1e-9))


class RecordPipeline:
    def __init__(
        self,
        *,
        store: Store,
        writer: RecordWriter,
        record: Record,
        asr: Transcriber,
        translator: Optional[Translator],
        directions: Dict[str, str],
        emit: Callable[[dict], None],
        on_summary_queued: Callable[[], None] = lambda: None,
        interim_translate_sec: float = 4.0,
        text_rules: Optional[TextRules] = None,
    ):
        self.store = store
        self.writer = writer
        self.record = record
        self.asr = asr
        self.translator = translator
        self.directions = dict(directions)
        self.emit = emit
        self.on_summary_queued = on_summary_queued
        # 話者分離の結果（ファイル）。(開始, 終了) → 話者番号。ライブではまだ使わない
        self.speaker_of: Optional[Callable[[float, float], Optional[int]]] = None
        self.interim_translate_sec = interim_translate_sec
        self.rules = text_rules or TextRules()
        self.interval = record.interval_sec
        self.next_section = 1  # まだ閉じていない最初の区間
        self.finalized: set = set()
        self.latest_rev: Dict[str, int] = {}
        self._texts: Dict[str, str] = {}  # 途中確定した発話の本文（次の認識の文脈）
        self._interim_tr: Dict[str, tuple] = {}  # key -> (仮訳した時点の長さ, 本文)
        self.utterance_count = 0
        self._lock = threading.RLock()

    # --- 共通 ---
    def set_direction(self, source: str, direction: str) -> None:
        """会話中の設定変更は次の発話から適用する。"""
        parse_direction(direction)
        self.directions[source] = direction

    def _speaker(self, chunk: Chunk) -> Optional[int]:
        """話者分離の結果があれば、この発話の話者番号。"""
        return self.speaker_of(chunk.t_start, chunk.t_end) if self.speaker_of else None

    def _base(self, chunk: Chunk) -> dict:
        sp = self._speaker(chunk)
        if sp:
            from .diarize import speaker_name

            label = speaker_name(sp, self.record.settings.get("speaker_names"))
        else:
            label = SOURCE_LABELS.get(chunk.source, chunk.source)
        return {
            "record_id": self.record.id,
            "utterance_id": chunk.key,
            "source": chunk.source,
            "speaker": sp,
            "source_label": label,
            "t_start": round(chunk.t_start, 3),
            "time": self.time_label(chunk.t_start),
            "revision": chunk.revision,
        }

    def wall_iso(self, t: float) -> Optional[str]:
        w = self.record.wall_for(t)
        return w.isoformat(timespec="seconds") if w else None

    def time_label(self, t: float) -> str:
        w = self.record.wall_for(t) if self.record.kind == "live" else None
        if w:
            return w.strftime("%H:%M:%S")
        from .output import fmt_pos

        return fmt_pos(t)

    def _recognize(self, chunk: Chunk, final: bool):
        direction = chunk.direction or self.directions.get(chunk.source, "auto")
        lang, translate = parse_direction(direction)
        res = self.asr.transcribe(
            chunk.audio,
            language=lang,
            prompt=self.rules.asr_prompt(self._texts.get(chunk.prev_key) if chunk.prev_key else None),
            skip_before=chunk.overlap,
            fast=not final,
        )
        # 聞き間違いの定番だけの発話は空にし（捨てる）、残すものは置換リストで表記を直す
        res.text = "" if self.rules.drop(res.text) else self.rules.apply(res.text.strip())
        return res, direction, translate

    def note_chunk(self, chunk: Chunk) -> None:
        with self._lock:
            if chunk.revision > self.latest_rev.get(chunk.key, -1):
                self.latest_rev[chunk.key] = chunk.revision

    def is_stale(self, key: str, revision: int, final: bool) -> bool:
        with self._lock:
            if final:
                return False
            return key in self.finalized or revision < self.latest_rev.get(key, -1)

    # --- 暫定 ---
    def handle_interim(self, chunk: Chunk) -> Optional[TranslateJob]:
        if self.is_stale(chunk.key, chunk.revision, False):
            return None
        res, direction, translate = self._recognize(chunk, final=False)
        if self.is_stale(chunk.key, chunk.revision, False) or not res.text:
            return None
        self.emit({**self._base(chunk), "type": "interim", "text": res.text, "language": res.language,
                   "status": "認識中"})
        if not translate or self.translator is None:
            return None
        last_len, last_text = self._interim_tr.get(chunk.key, (0.0, ""))
        due = chunk.duration - last_len >= self.interim_translate_sec
        sentence_end = res.text.endswith(_SENTENCE_END) and res.text != last_text
        if not (due or sentence_end):
            return None
        self._interim_tr[chunk.key] = (chunk.duration, res.text)
        src = res.language
        return TranslateJob(chunk.key, chunk.source, res.text, src, other_language(src),
                            chunk.revision, final=False, record_id=self.record.id)

    def handle_discard(self, chunk: Chunk) -> None:
        with self._lock:
            self.finalized.add(chunk.key)
        self.emit({**self._base(chunk), "type": "discard"})

    # --- 確定 ---
    def handle_final(self, chunk: Chunk) -> Optional[TranslateJob]:
        with self._lock:
            self.finalized.add(chunk.key)
        section = section_index(chunk.t_start, self.interval)
        try:
            res, direction, translate = self._recognize(chunk, final=True)
        except Exception as e:  # noqa: BLE001  認識失敗は欠落と区別して記録する
            from .diag import diag

            diag.error(f"認識に失敗（{chunk.source}、{chunk.duration:.1f} 秒）: {type(e).__name__}: {e}")
            self.store.add_event(self.record.id, chunk.t_start, "asr_failed", chunk.source, str(e))
            self.emit({**self._base(chunk), "type": "error", "kind": "asr_failed", "message": str(e)})
            return None
        text = res.text.strip()
        if not text:
            self.emit({**self._base(chunk), "type": "discard"})
            if chunk.prev_key:
                self._texts.pop(chunk.prev_key, None)
            return None
        if chunk.reason == "max":
            self._texts[chunk.key] = text
        if chunk.prev_key:
            self._texts.pop(chunk.prev_key, None)
        self.store.save_utterance(
            id=chunk.key, record_id=self.record.id, section=section, source=chunk.source,
            t_start=chunk.t_start, t_end=chunk.t_end, wall_start=self.wall_iso(chunk.t_start),
            language=res.language, lang_uncertain=res.uncertain, direction=direction, text=text,
            speaker=self._speaker(chunk),
        )
        self.utterance_count += 1
        job = None
        if translate and self.translator is not None:
            tgt = other_language(res.language)
            self.store.save_translation(chunk.key, res.language, tgt, None, "pending")
            job = TranslateJob(chunk.key, chunk.source, text, res.language, tgt, chunk.revision,
                               final=True, record_id=self.record.id, section=section)
        self.emit({**self._base(chunk), "type": "final", "text": text, "language": res.language,
                   "language_uncertain": res.uncertain, "section": section,
                   "translation": "翻訳中" if job else None})
        if section < self.next_section:  # 既に閉じた区間（境界をまたいだ発話の確定が遅れた場合）
            self.writer.write_section(self.record.id, section)
        return job

    # --- 翻訳 ---
    def translate(self, job: TranslateJob) -> bool:
        """成功または不要なら True。確定訳の失敗は False（呼び出し側で再試行）。"""
        if self.is_stale(job.key, job.revision, job.final):
            return True  # 確定済みの発話の古い仮訳は捨てる
        base = {"record_id": self.record.id, "utterance_id": job.key, "source": job.source,
                "revision": job.revision, "src": job.src, "tgt": job.tgt}
        try:
            out = self.translator.translate(job.text, job.src, job.tgt)
        except Exception as e:  # noqa: BLE001
            if job.final:
                self.store.save_translation(job.key, job.src, job.tgt, None, "failed")
                self.emit({**base, "type": "translation_failed", "message": str(e), "status": "再試行"})
                self._rewrite_if_closed(job.key)
                return False
            return True
        if not job.final:
            if self.is_stale(job.key, job.revision, False):
                return True
            self.emit({**base, "type": "translation", "text": out, "provisional": True, "status": "暫定"})
            return True
        self.store.save_translation(job.key, job.src, job.tgt, out, "ok")
        self.emit({**base, "type": "translation", "text": out, "provisional": False})
        self._rewrite_if_closed(job.key)
        return True

    def _rewrite_if_closed(self, key: str) -> None:
        u = self.store.utterance(key)
        if u["section"] < self.next_section:
            self.writer.write_section(self.record.id, u["section"])

    # --- 区間 ---
    def close_section(self, idx: int, t_end: float) -> None:
        """区間を閉じる。発話があれば本文・対訳を出力し、要約を待ち行列に入れる。"""
        t_start = (idx - 1) * self.interval
        n = len(self.store.utterances(self.record.id, idx))
        events = self.store.events(self.record.id, t_start, t_end)
        notes = []
        if any(e["kind"] == "input_lost" for e in events):
            notes.append("入力の欠落あり")
        if any(e["kind"] == "asr_failed" for e in events):
            notes.append("認識失敗あり")
        if n == 0:
            notes.insert(0, "発話なし")
        note = "・".join(notes) or None
        self.store.close_section(self.record.id, idx, t_start, t_end, note,
                                 "pending" if n else "none")
        files = self.writer.write_section(self.record.id, idx) if n else []
        self.next_section = idx + 1
        self.store.update_record(self.record.id, position=t_end)
        self.emit({"type": "section_closed", "record_id": self.record.id, "section": idx,
                   "t_start": t_start, "t_end": t_end, "utterances": n, "note": note,
                   "files": [str(f) for f in files],
                   "status": "本文保存済み・要約待ち" if n else (note or "")})
        if n:
            self.on_summary_queued()

    def close_until(self, t: float, open_start: Optional[float]) -> None:
        """経過時刻 t までに終わった区間を閉じる。open_start（未確定の発話の最も早い開始時刻）が
        区間内にある間は、その発話の確定を待つ。"""
        while True:
            boundary = self.next_section * self.interval
            if boundary > t:
                return
            if open_start is not None and open_start < boundary:
                return
            self.close_section(self.next_section, boundary)

    def finish(self, t_stop: float, status: str, message: Optional[str] = None) -> dict:
        last = last_section_index(t_stop, self.interval)
        for idx in range(self.next_section, last + 1):
            self.close_section(idx, min(idx * self.interval, t_stop))
        full = self.writer.write_full(self.record.id)
        self.store.update_record(self.record.id, status=status, position=t_stop, message=message)
        pending_tr = len([u for u in self.store.utterances(self.record.id) if u["tr_status"] in ("pending", "failed")])
        info = {"type": "record_finished", "record_id": self.record.id, "status": status,
                "folder": self.record.folder, "full": str(full), "utterances": self.utterance_count,
                "sections": last, "untranslated": pending_tr, "message": message}
        self.emit(info)
        return info
