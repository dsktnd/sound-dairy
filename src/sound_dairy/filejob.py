"""録音済みファイルの変換（F-01, UI-02）。

元音声の先頭を 0 秒とし、再生位置で区間を分ける（処理時間には左右されない）。
発話がある箇所だけを認識し、確定分はその都度保存する。キャンセル時は確定分を「中断」として残す。
ライブ開始時は区間の途中でも保留し（hold）、終了後に続きから処理する（UI-03）。
"""

from __future__ import annotations

import json
import threading
from typing import Callable, Optional

import numpy as np

from .audio_io import AudioInfo, iter_pcm
from .pipeline import RecordPipeline
from .settings import SAMPLE_RATE, VadSettings
from .vad import Chunk, Segmenter


class FileJob:
    def __init__(
        self,
        pipeline: RecordPipeline,
        info: AudioInfo,
        vad: Callable[[np.ndarray], float],
        vad_cfg: VadSettings,
        translate_retries: int = 1,
        diarizer_factory: Optional[Callable[[], object]] = None,
        num_speakers: int = 0,
        diarize_threshold: float = 0.5,
        job_id: Optional[str] = None,
        start: float = 0.0,
        max_speakers: int = 0,
        on_turns: Optional[Callable[[list, dict, str, bool], None]] = None,
    ):
        self.pipeline = pipeline
        self.info = info
        self.emit = pipeline.emit
        self.translate_retries = translate_retries
        self.segmenter = Segmenter("file", vad, vad_cfg, self._on_chunk, interim=False)
        self._cancel = threading.Event()
        self._run_ok = threading.Event()
        self._run_ok.set()
        self.start = max(0.0, float(start))  # 続きから処理するときの開始位置（秒）
        self.position = self.start
        self.result: Optional[dict] = None
        self.diarizer_factory = diarizer_factory
        self.job_id = job_id
        self.on_hold: Callable[[], None] = lambda: None  # 保留・再開したとき
        self.num_speakers = num_speakers
        self.max_speakers = max_speakers
        # 話者の判別が済んだとき (区切り, 声の特徴, 声のモデル, 続きからか)。
        # 続きから処理するときは、前半の発話にも同じ話者番号を付け直す
        self.on_turns = on_turns
        self.diarize_threshold = diarize_threshold
        self._changes: list = []  # 話者が替わる時刻（ここで発話を区切る）

    # --- 操作（別スレッドから呼べる） ---
    def cancel(self) -> None:
        self._cancel.set()
        self._run_ok.set()

    def hold(self) -> None:
        if self._run_ok.is_set() and not self._cancel.is_set():
            self._run_ok.clear()
            self.on_hold()
            self.pipeline.store.update_record(self.pipeline.record.id, status="held")
            self.emit({"type": "file_held", "record_id": self.pipeline.record.id,
                       "position": round(self.position, 1), "status": "ライブ中のため保留"})

    def resume(self) -> None:
        if not self._run_ok.is_set():
            self.pipeline.store.update_record(self.pipeline.record.id, status="processing")
            self.emit({"type": "file_resumed", "record_id": self.pipeline.record.id})
            self._run_ok.set()
            self.on_hold()

    @property
    def held(self) -> bool:
        return not self._run_ok.is_set()

    # --- 処理 ---
    def _on_chunk(self, chunk: Chunk) -> None:
        if chunk.kind != "final":
            return
        self.pipeline.note_chunk(chunk)
        job = self.pipeline.handle_final(chunk)
        if job:
            for _ in range(self.translate_retries + 1):
                if self.pipeline.translate(job):
                    break

    def _diarize(self) -> bool:
        """話者分離（文字起こしの前に音声全体で行う）。キャンセルされたら False。
        失敗しても文字起こしは続ける（話者なしになる）。"""
        from .diag import diag
        from .diarize import assign, speaker_changes

        rec = self.pipeline.record
        duration = self.info.duration or 0.0
        last = [-1.0]

        def progress(frac: float) -> bool:
            self._run_ok.wait()  # ライブ中は保留
            if frac - last[0] >= 0.01:
                last[0] = frac
                self.emit({"type": "progress", "record_id": rec.id, "phase": "diarize",
                           "position": round(frac * duration, 1), "duration": round(duration, 1),
                           "percent": round(frac * 100, 1), "status": "話者を判別中"})
            return self._cancel.is_set()

        try:
            self.emit({"type": "progress", "record_id": rec.id, "phase": "diarize", "position": 0.0,
                       "duration": round(duration, 1), "percent": 0.0, "status": "話者を判別中"})
            blocks = []
            for block in iter_pcm(self.info.path):
                if self._cancel.is_set():
                    return False
                blocks.append(block)
            audio = np.concatenate(blocks) if blocks else np.zeros(0, dtype=np.float32)
            del blocks
            diarizer = self.diarizer_factory()
            import time

            t0 = time.monotonic()
            turns = diarizer.process(audio, self.num_speakers, self.diarize_threshold, progress=progress,
                                      max_speakers=self.max_speakers)
            if self._cancel.is_set():
                return False
            n = len({x.speaker for x in turns})
            diag.write(f"話者分離: {n} 人、{len(turns)} 区切り、{len(audio) / SAMPLE_RATE:.0f} 秒の音声を "
                       f"{time.monotonic() - t0:.1f} 秒で処理 {getattr(diarizer, 'timing', '')}")
        except Exception as e:  # noqa: BLE001
            diag.error(f"話者分離に失敗: {type(e).__name__}: {e}")
            self.emit({"type": "status", "message": f"話者を分けられませんでした（本文は作成します）: {e}"})
            return True
        settings = dict(rec.settings)
        settings["diarization"] = {"speakers": n, "requested": self.num_speakers, "max": self.max_speakers}
        rec.settings = settings
        self.pipeline.store.update_record(rec.id, settings_json=json.dumps(settings, ensure_ascii=False))
        if self.on_turns is not None:
            self.on_turns(turns, getattr(diarizer, "voices", {}), getattr(diarizer, "voice_model", ""),
                          self.start > 0)
        self.pipeline.speaker_of = lambda a, b: assign(turns, a, b)
        self._changes = [t for t in speaker_changes(turns) if t > self.start]
        self.emit({"type": "speakers", "record_id": rec.id, "count": n})
        return True

    def _feed(self, block: np.ndarray) -> None:
        """音声を発話検出に渡す。話者が替わる時刻をまたぐときは、そこで発話を区切る
        （間を置かずに話者が替わると、1 つの発話にまとまって話者を付け分けられないため）。"""
        end = self.position + len(block) / SAMPLE_RATE
        while self._changes and self._changes[0] < end:
            t = self._changes.pop(0)
            if t > self.position:
                n = int(round((t - self.position) * SAMPLE_RATE))
                self.segmenter.feed(block[:n], self.position)
                self.position += n / SAMPLE_RATE
                block = block[n:]
            self.segmenter.cut("speaker")
        self.segmenter.feed(block, self.position)
        self.position += len(block) / SAMPLE_RATE

    def run(self) -> dict:
        rec_id = self.pipeline.record.id
        duration = self.info.duration
        self.pipeline.store.update_record(rec_id, status="processing", duration=duration)
        self.emit({"type": "file_started", "record_id": rec_id, "job_id": self.job_id, "path": str(self.info.path),
                   "name": getattr(self, "name", None),
                   "duration": round(duration, 1), "resumed_from": round(self.start, 1) if self.start else None})
        last_pct = -1.0
        status, message = "completed", None
        if self.diarizer_factory is not None and not self._diarize():
            self.result = self.pipeline.finish(self.position, "interrupted", "キャンセルされました")
            return self.result
        try:
            for block in iter_pcm(self.info.path, start=self.start):
                self._run_ok.wait()
                if self._cancel.is_set():
                    status, message = "interrupted", "キャンセルされました（確定分のみ保存）"
                    break
                self._feed(block)
                self.pipeline.close_until(self.position, self.segmenter.current_start)
                pct = min(100.0, self.position / duration * 100) if duration else 0.0
                if pct - last_pct >= 0.5:
                    last_pct = pct
                    self.emit({"type": "progress", "record_id": rec_id, "position": round(self.position, 1),
                               "duration": round(duration, 1), "percent": round(pct, 1)})
            else:
                self.segmenter.flush("end")
        except Exception as e:  # noqa: BLE001  途中で壊れていた場合も確定分は残す
            status, message = "interrupted", f"処理を中断しました: {e}"
        # 正常終了は元音声の長さまで（端数の区間も対象）、中断は処理済みの位置まで
        t_stop = (duration or self.position) if status == "completed" else self.position
        if status == "completed" and self.pipeline.utterance_count == 0:
            message = "発話が検出されませんでした"
        self.result = self.pipeline.finish(t_stop, status, message)
        return self.result
