"""処理エンジン全体の制御。

- 内部履歴・出力・要約の待ち行列をまとめて持つ。
- 起動時に異常終了した記録を復旧し、未完了の要約を自動で再開する（DEV-02）。
- ライブ中に追加されたファイルは待機列に入れ、ファイル処理中にライブを始めたらファイル側を保留する（UI-03）。
- C# アプリからは serve()（標準入出力の JSON Lines）で操作する。
"""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional

import numpy as np

from .audio_io import AudioInfo, probe
from .diag import diag
from .filejob import FileJob
from .live import MODES, LiveSession
from .output import RecordWriter, dated_folder, is_day_folder, speaker_label
from .pipeline import RecordPipeline, TranslateJob, last_section_index, section_index
from .settings import Settings, app_root, bundle_root, other_language, portable_home
from .store import Store
from .textfix import TextRules
from .summarize import LlamaCppLLM, SummaryService


def offline_mode() -> None:
    """通常利用時はネットワークに接続しない（F-05, T10）。"""
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    os.environ["HF_HUB_DISABLE_IMPLICIT_TOKEN"] = "1"


def check_records_dir(value: str) -> str:
    """記録の保存先を確かめる。作れない・書き込めない場所は断る。返すのは保存する値
    （ポータブル版の配布フォルダーの中なら、データフォルダーからの相対パスにする）。"""
    value = (value or "").strip().strip('"')
    if not value:
        return ""
    probe_settings = Settings(records_dir=value)
    path = probe_settings.records_path()
    if not Path(os.path.expandvars(os.path.expanduser(value))).is_absolute() and not bundle_root():
        raise ValueError("記録の保存先は「C:\\Users\\…」のように、ドライブから始まる場所を指定してください")
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write-test-{os.getpid()}"
        probe.write_text("")
        probe.unlink()
    except OSError as e:
        raise ValueError(f"記録の保存先に書き込めません: {path}（{e.strerror or e}）") from None
    root = bundle_root()
    if root is not None and portable_home() is not None:
        try:
            path.resolve().relative_to(root.resolve())
            return os.path.relpath(path.resolve(), app_root().resolve())
        except ValueError:
            pass
    return str(path)


class Engine:
    def __init__(
        self,
        settings: Settings,
        emit: Callable[[dict], None] = lambda e: None,
        root: Optional[Path] = None,
        asr_factory: Optional[Callable[[], object]] = None,
        translator_factory: Optional[Callable[[], object]] = None,
        llm_factory: Optional[Callable[[], object]] = None,
        vad_factory: Optional[Callable[[], object]] = None,
        diarizer_factory: Optional[Callable[[], object]] = None,
        start_summaries: bool = True,
    ):
        settings.validate()
        self.settings = settings
        self.text_rules = TextRules.from_settings(settings)
        self.emit = emit
        self.root = Path(root) if root else app_root()
        self.store = Store(self.root / "history.sqlite3")
        self.writer = RecordWriter(self.store)
        self._asr_factory = asr_factory or self._default_asr
        self._diarizer_factory = diarizer_factory  # 試験用（省略時はモデルから作る）
        self._asr_stale = False
        self._translator_factory = translator_factory or self._default_translator
        self._vad_factory = vad_factory or self._default_vad
        self._asr = None
        self._translator = None
        self._model_lock = threading.Lock()
        self._llm_is_default = llm_factory is None
        self.summaries = SummaryService(self.store, self.writer, llm_factory or self._default_llm, emit)
        self.live: Optional[LiveSession] = None
        self.file_job: Optional[FileJob] = None
        self._file_thread: Optional[threading.Thread] = None
        self._file_queue: List[dict] = []
        self._current_req: Optional[dict] = None  # 処理中のファイル（待機列の保存用）
        self._closing = False
        self._regroup_thread: Optional[threading.Thread] = None
        self._regroup_cancel = threading.Event()
        self._lock = threading.RLock()
        self.recovered = self.recover()
        if start_summaries:
            self.summaries.start()

    # --- モデル ---
    def _default_asr(self):
        from .asr import WhisperAsr
        from .models import whisper_model_arg

        s = self.settings

        def whisper():
            return WhisperAsr(whisper_model_arg(s), compute_type=s.whisper_compute_type, cpu_threads=s.cpu_threads)

        if s.ja_asr == "haas":
            from .models import sherpa_installed

            path = s.ja_model_path()
            if sherpa_installed(path):
                from .asr_ja import HybridAsr, SherpaJaAsr

                diag.write(f"文字起こし: 日本語は {path.name}、英語・判定は Whisper")
                return HybridAsr(SherpaJaAsr(path, threads=s.cpu_threads), whisper)
            self.emit({"type": "status", "message": "日本語専用モデルが未導入のため、日本語も Whisper で"
                       "文字起こしします（「モデル」で取得できます）"})
        return whisper()

    def _default_translator(self):
        from .models import english_translation, model_path
        from .translate import LocalTranslator

        s = self.settings
        return LocalTranslator({("ja", "en"): s.resolve_model(s.mt_ja_en),
                                ("en", "ja"): model_path(s, english_translation(s))}, threads=s.cpu_threads)

    def _default_llm(self):
        s = self.settings
        return LlamaCppLLM(s.resolve_model(s.llm_model), n_ctx=s.llm_ctx, n_threads=s.llm_threads)

    def _default_vad(self):
        from .vad import SileroVad

        return SileroVad()

    @property
    def asr(self):
        with self._model_lock:
            if self._asr is None:
                self.emit({"type": "status", "message": "文字起こしモデルを読み込み中"})
                try:
                    t0 = time.monotonic()
                    self._asr = self._asr_factory()
                    diag.write(f"文字起こしモデルを読み込みました（{type(self._asr).__name__}、"
                               f"{time.monotonic() - t0:.1f} 秒）")
                except Exception as e:  # noqa: BLE001
                    diag.error(f"文字起こしモデルを読み込めません: {type(e).__name__}: {e}")
                    raise RuntimeError(
                        "文字起こしモデルを読み込めません。初回は `sound-dairy models --download` で"
                        f"モデルを準備してください（{type(e).__name__}）"
                    ) from e
            return self._asr

    def check_models(self, directions) -> None:
        """「開始」時の確認。必要なモデルがなければ入力を開く前に止める。"""
        from .models import m2m_installed, opus_installed
        from .settings import parse_direction

        requests = [parse_direction(d) for d in directions]
        if self._asr_stale:
            self.reset_models()
        asr = self.asr
        if hasattr(asr, "whisper_available"):
            langs = [lang for lang, _ in requests]
            if any(lang != "ja" for lang in langs) and not asr.whisper_available():
                if "en" in langs:
                    raise RuntimeError("英語の文字起こしに使うモデル（Whisper）が未導入です。「モデル」で取得してください")
                self.emit({"type": "status", "message": "Whisper が未導入のため日英の自動判定はできません。"
                           "日本語として文字起こしします（英語も使うなら「モデル」で取得してください）"})
        tr = self.translator
        if hasattr(tr, "model_dirs"):
            missing = [str(p) for (src, _), p in tr.model_dirs.items()
                       if any(enabled and lang in (None, src) for lang, enabled in requests)
                       and not (opus_installed(Path(p)) or m2m_installed(Path(p)))]
            if missing:
                raise RuntimeError("翻訳モデルがありません（翻訳オフなら不要）。`sound-dairy models --download` "
                                   "で準備してください: " + ", ".join(missing))
        if not self.settings.resolve_model(self.settings.llm_model).exists() and self._llm_is_default:
            self.emit({"type": "status", "message": "要約モデルが未導入のため、要約は作成されません（本文は保存します）"})

    def reset_models(self) -> bool:
        """モデルの導入後・認識方式の変更後に読み込み直す（実行中の記録がないときだけ）。"""
        with self._model_lock:
            if not (self.live and self.live.state != "stopped") and not self.file_job:
                self._asr = None
                self._translator = None
                self._asr_stale = False
                return True
            return False

    @property
    def translator(self):
        with self._model_lock:
            if self._translator is None:
                self._translator = self._translator_factory()
            return self._translator

    # --- 記録 ---
    def _new_record(self, name: Optional[str], kind: str, extra: dict, source_path=None):
        now = datetime.now()
        rid = uuid.uuid4().hex
        recorded = (extra.get("recorded") or {}).get("start")  # 録音した日。不明・ライブは今日
        start = datetime.fromisoformat(recorded) if recorded else now
        folder = dated_folder(self.settings.records_path(), start, rid)
        folder.mkdir(parents=True, exist_ok=True)
        return self.store.create_record(
            record_id=rid, name=name or f"{now:%Y-%m-%d %H:%M} の記録", kind=kind, folder=folder,
            interval_sec=self.settings.interval_sec, settings=extra, source_path=source_path,
            status="running" if kind == "live" else "processing",
            created_at=now.isoformat(timespec="seconds"),
        )

    def _pipeline(self, record, directions: Dict[str, str]) -> RecordPipeline:
        return RecordPipeline(
            store=self.store, writer=self.writer, record=record, asr=self.asr,
            translator=self.translator, directions=directions, emit=self.emit,
            on_summary_queued=self.summaries.kick,
            interim_translate_sec=self.settings.translation_interim_sec,
            text_rules=self.text_rules,
        )

    # --- ライブ ---
    def start_live(self, mode: str = "both", name: Optional[str] = None,
                   directions: Optional[Dict[str, str]] = None, ticker: bool = True,
                   clock=None) -> LiveSession:
        with self._lock:
            if self.live and self.live.state != "stopped":
                raise RuntimeError("ライブ記録は既に実行中です")
            if mode not in MODES:
                raise ValueError(f"入力モードは {', '.join(MODES)} のいずれかです")
            s = self.settings
            dirs = {"mic": s.mic_direction, "pc": s.pc_direction}
            dirs.update(directions or {})
            sources = MODES[mode]
            dirs = {k: v for k, v in dirs.items() if k in sources}
            # モデルの確認を先に行い、失敗したら入力を開かない
            self.check_models(dirs.values())
            if self.file_job and self._file_thread and self._file_thread.is_alive():
                self.file_job.hold()
            rec = self._new_record(name, "live", {"mode": mode, "directions": dirs})
            session = LiveSession(
                self._pipeline(rec, dirs), sources, self._vad_factory, s.vad, clock=clock,
                on_summary_hold=self.summaries.hold, ticker=ticker,
            )
            self.live = session
            session.start()
            return session

    def stop_live(self) -> dict:
        with self._lock:
            if not self.live:
                raise RuntimeError("ライブ記録は実行されていません")
            info = self.live.stop()
            if self.file_job:
                self.file_job.resume()
            self._start_next_file()
            return info

    # --- ファイル ---
    def check_file(self, path: str) -> AudioInfo:
        return probe(Path(path))

    def busy(self) -> bool:
        """ライブ記録中か、処理中・処理待ちのファイルがある。"""
        live = self.live is not None and self.live.state != "stopped"
        files = (self._file_thread is not None and self._file_thread.is_alive()) or bool(self._file_queue)
        return live or files or self.regrouping()

    def add_file(self, path: str, name: Optional[str] = None, direction: Optional[str] = None,
                 wait: bool = False, diarize: Optional[bool] = None, speakers: int = 0,
                 max_speakers: int = 0) -> Optional[dict]:
        """speakers: 話者の人数（0 は自動）。max_speakers: 自動のときの上限（0 はなし）。diarize 省略時は設定（diarize_files）に従う。"""
        info = probe(Path(path))  # 対応外・破損はここで理由を返す（元ファイルは変更しない）
        self._check_speakers(speakers, max_speakers)
        from .recdate import recording_time

        rt = recording_time(info.path, info.duration)
        req = {"id": uuid.uuid4().hex[:12], "info": info, "name": name or info.path.stem,
               "direction": direction or self.settings.file_direction,
               "diarize": self.settings.diarize_files if diarize is None else bool(diarize),
               "speakers": int(speakers), "max_speakers": int(max_speakers), "recorded": rt.as_dict() if rt else None}
        self.check_models([req["direction"]])
        return self._enqueue(req, wait)

    @staticmethod
    def _check_speakers(speakers: int, max_speakers: int) -> None:
        if not 0 <= int(speakers) <= 20 or not 0 <= int(max_speakers) <= 20:
            raise ValueError("話者の人数は 0（自動）～20 で指定してください")

    def _enqueue(self, req: dict, wait: bool = False) -> Optional[dict]:
        """待機列に入れる（何も処理していなければすぐ始める）。待機列はファイルにも保存する。"""
        info: AudioInfo = req["info"]
        with self._lock:
            busy_live = self.live is not None and self.live.state not in ("stopped",)
            busy_file = self._file_thread is not None and self._file_thread.is_alive()
            if busy_live or busy_file:
                self._file_queue.append(req)
                self._save_queue()
                self.emit({"type": "file_queued", "job_id": req["id"], "name": req["name"], "path": str(info.path),
                           "position": len(self._file_queue), "resume": bool(req.get("resume_record")),
                           "status": "ライブ終了後に処理" if busy_live else "待機中"})
                return {"job_id": req["id"], "queued": True, "position": len(self._file_queue)}
            result = self._run_file(req, wait)
            return result if wait else {"job_id": req["id"], "queued": False, "position": 0}

    # --- 待機列の保存（アプリを閉じても次に起動したとき続ける） ---
    @property
    def _queue_path(self) -> Path:
        return self.root / "file_queue.json"

    @staticmethod
    def _req_json(req: dict) -> dict:
        return {"id": req["id"], "path": str(req["info"].path), "name": req["name"], "direction": req["direction"],
                "diarize": bool(req.get("diarize")), "speakers": int(req.get("speakers") or 0),
                "max_speakers": int(req.get("max_speakers") or 0),
                "recorded": req.get("recorded"), "resume_record": req.get("resume_record"),
                "record_id": req.get("record_id")}

    def _save_queue(self) -> None:
        """処理中（中断したものを含む）と待機中のファイルを保存する。空ならファイルを消す。"""
        with self._lock:
            items = ([self._req_json(self._current_req)] if self._current_req else []) + \
                [self._req_json(r) for r in self._file_queue]
        try:
            if not items:
                self._queue_path.unlink(missing_ok=True)
                return
            tmp = self._queue_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": 1, "items": items}, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self._queue_path)
        except OSError as e:
            diag.error(f"待機列を保存できません: {e}")

    def queued_paths(self) -> List[str]:
        """保存した待機列が使うファイル（受け取ったファイルを消さないため）。"""
        try:
            data = json.loads(self._queue_path.read_text(encoding="utf-8"))
            return [it["path"] for it in data.get("items", [])]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def resume_pending(self) -> int:
        """前回閉じたときに残っていたファイル（途中だったものは続きから）を待機列に戻して処理を始める。"""
        try:
            data = json.loads(self._queue_path.read_text(encoding="utf-8"))
            items = list(data.get("items", []))
        except FileNotFoundError:
            return 0
        except (OSError, ValueError) as e:
            diag.error(f"前回の待機列を読めません: {e}")
            return 0
        reqs = []
        for it in items:
            try:
                rid = it.get("resume_record") or it.get("record_id")
                if rid:  # 途中だった（閉じた・異常終了した）ファイルは続きから
                    reqs.append(self._resume_req(rid, job_id=it.get("id")))
                    continue
                info = probe(Path(it["path"]))
                req = {"id": it.get("id") or uuid.uuid4().hex[:12], "info": info, "name": it.get("name") or info.path.stem,
                       "direction": it.get("direction") or self.settings.file_direction,
                       "diarize": bool(it.get("diarize")), "speakers": int(it.get("speakers") or 0),
                       "max_speakers": int(it.get("max_speakers") or 0),
                       "recorded": it.get("recorded")}
                self.check_models([req["direction"]])
                reqs.append(req)
            except Exception as e:  # noqa: BLE001  1 つ使えなくても残りは続ける
                self.emit({"type": "file_failed", "job_id": it.get("id"), "name": it.get("name", ""),
                           "path": it.get("path", ""), "message": f"前回の続きを処理できません: {e}"})
        with self._lock:
            self._file_queue.extend(reqs)
            self._save_queue()
        for req in reqs:
            self.emit({"type": "file_queued", "job_id": req["id"], "name": req["name"], "path": str(req["info"].path),
                       "position": 0, "resume": bool(req.get("resume_record")), "status": "待機中"})
        if reqs:
            self.emit({"type": "status", "message": f"前回閉じたときに残っていたファイル {len(reqs)} 件の処理を再開します"})
        self._start_next_file()
        return len(reqs)

    # --- 続きから処理 ---
    def resume_info(self, rec) -> dict:
        """続きから処理できるか（履歴の画面用）。from は再開する位置（秒）。"""
        if rec.kind != "file" or rec.status not in ("interrupted", "incomplete"):
            return {"possible": False}
        if any(r.get("resume_record") == rec.id for r in self._file_queue) or \
                (self.file_job is not None and self.file_job.pipeline.record.id == rec.id):
            return {"possible": False, "reason": "処理待ちに入っています"}
        start = self._resume_start(rec)
        if not rec.source_path or not Path(rec.source_path).is_file():
            return {"possible": False, "reason": "元の録音ファイルが見つかりません", "from": start}
        if rec.duration and start >= rec.duration - 1.0:
            return {"possible": False, "reason": "最後まで処理済みです", "from": start}
        return {"possible": True, "from": round(start, 1)}

    def _resume_start(self, rec) -> float:
        """続きの開始位置: 最後に確定した発話の終わり。確定前だった発話（最長でも途中確定の長さ）を
        取りこぼさないよう、中断した位置からその分だけ戻った位置より後にはしない。"""
        utts = self.store.utterances(rec.id)
        last_end = max((u["t_end"] for u in utts), default=0.0)
        back = (rec.position or 0.0) - self.settings.vad.max_utterance_sec - 1.0
        return max(0.0, last_end, min(back, rec.position or 0.0))

    def _resume_req(self, record_id: str, job_id: Optional[str] = None) -> dict:
        rec = self.store.record(record_id)
        if rec.kind != "file":
            raise ValueError("ファイルの記録だけ続きから処理できます")
        if rec.status == "completed":
            raise ValueError("最後まで処理済みです")
        if not rec.source_path or not Path(rec.source_path).is_file():
            raise ValueError(f"元の録音ファイルが見つかりません: {rec.source_path}")
        info = probe(Path(rec.source_path))
        opts = rec.settings.get("file_options") or {}
        direction = rec.settings.get("direction") or self.settings.file_direction
        self.check_models([direction])
        return {"id": job_id or uuid.uuid4().hex[:12], "info": info, "name": rec.name, "direction": direction,
                "diarize": bool(opts.get("diarize", "diarization" in rec.settings)),
                "speakers": int(opts.get("speakers") or 0), "max_speakers": int(opts.get("max_speakers") or 0),
                "recorded": rec.settings.get("recorded"),
                "resume_record": rec.id}

    def resume_file(self, record_id: str, wait: bool = False) -> Optional[dict]:
        """中断した記録を続きから処理する（待機列に入れる）。同じ記録に追記する。"""
        rec = self.store.record(record_id)
        state = self.resume_info(rec)
        if not state.get("possible"):
            raise ValueError(state.get("reason") or "この記録は続きから処理できません")
        return self._enqueue(self._resume_req(rec.id), wait)

    def _run_file(self, req: dict, wait: bool) -> Optional[dict]:
        info: AudioInfo = req["info"]
        start = 0.0
        if req.get("resume_record"):
            rec = self.store.record(req["resume_record"])
            start = self._resume_start(rec)
            first = section_index(start, rec.interval_sec)
            self.store.delete_sections_from(rec.id, first)  # 続きの区間は閉じ直す（要約も作り直す）
            pipeline = self._pipeline(rec, {"file": req["direction"]})
            pipeline.next_section = first
            pipeline.utterance_count = len(self.store.utterances(rec.id))
            self.store.update_record(rec.id, status="processing", message=None)
        else:
            extra = {"direction": req["direction"],
                     "file_options": {"diarize": bool(req.get("diarize")), "speakers": int(req.get("speakers") or 0),
                                      "max_speakers": int(req.get("max_speakers") or 0)}}
            if req.get("recorded"):
                extra["recorded"] = req["recorded"]
            rec = self._new_record(req["name"] or info.path.stem, "file", extra, source_path=str(info.path.resolve()))
            if req.get("recorded"):  # 録音日時が分かれば、発話の時刻を実際の時刻で表示する
                rec.anchors = [[0.0, req["recorded"]["start"]]]
                self.store.update_record(rec.id, anchors=rec.anchors)
            pipeline = self._pipeline(rec, {"file": req["direction"]})
        req["record_id"] = rec.id
        job = FileJob(pipeline, info, self._vad_factory(), self.settings.vad,
                      diarizer_factory=self._diarizer_factory_for(req), num_speakers=req.get("speakers", 0),
                      diarize_threshold=self.settings.diarize_threshold, job_id=req.get("id"), start=start,
                      max_speakers=req.get("max_speakers", 0), on_turns=lambda *a: self._speakers_found(rec, *a))
        job.name = req["name"]
        job.on_hold = self._sync_summaries
        self.file_job = job
        self._sync_summaries()
        self._current_req = req
        self._save_queue()

        def run():
            job.run()
            with self._lock:
                self.file_job = None
                if self._closing and (job.result or {}).get("status") != "completed":
                    req["resume_record"] = rec.id  # アプリを閉じたので、次に起動したとき続きから
                else:
                    self._current_req = None
                self._save_queue()
            if not self._closing:
                self._start_next_file()
            self._sync_summaries()

        if wait:
            run()
            return job.result
        self._file_thread = threading.Thread(target=run, name="file", daemon=True)
        self._file_thread.start()
        return None

    def _diarizer_factory_for(self, req: dict):
        """話者分離を行うならその作り方。モデルがなければ知らせて、話者なしで進める。"""
        if not req.get("diarize"):
            return None
        if self._diarizer_factory is not None:
            return self._diarizer_factory
        from .diarize import SpeakerDiarizer, is_installed

        folder = self.settings.resolve_model(self.settings.diarize_model)
        if not is_installed(folder):
            self.emit({"type": "status", "message": "話者分離のモデルが未導入のため、話者は分けません（「モデル」で取得できます）"})
            return None
        return lambda: SpeakerDiarizer(folder, threads=self.settings.cpu_threads)

    def _sync_summaries(self) -> None:
        """ファイルの処理中は要約を待たせる（同時に動かすと CPU を取り合い、どちらも遅くなる）。
        ファイルがライブ記録のために止まっているあいだは待たせない。"""
        job = self.file_job
        self.summaries.hold(job is not None and not job.held, "ファイルの処理を優先", key="file")

    def _start_next_file(self) -> None:
        with self._lock:
            if self._closing:
                return
            if self.live and self.live.state != "stopped":
                return
            if self._file_thread and self._file_thread.is_alive() and self.file_job:
                return
            while self._file_queue:
                req = self._file_queue.pop(0)
                try:
                    self._run_file(req, wait=False)
                    return
                except Exception as e:  # noqa: BLE001  1 つ失敗しても次のファイルへ進む
                    self._current_req = None
                    self._save_queue()
                    self.emit({"type": "file_failed", "job_id": req["id"], "name": req["name"],
                               "path": str(req["info"].path), "message": str(e)})

    def cancel_file(self, all: bool = False) -> List[str]:
        """処理中のファイルをキャンセルする。all なら待機中のファイルも取り消す（取り消したパスを返す）。"""
        removed = []
        if all:
            with self._lock:
                queued, self._file_queue = self._file_queue, []
                self._save_queue()
            for req in queued:
                removed.append(str(req["info"].path))
                self.emit({"type": "file_removed", "job_id": req["id"], "path": str(req["info"].path)})
        if self.file_job:
            self.file_job.cancel()
        return removed

    def remove_queued(self, job_id: str) -> str:
        """待機中のファイルを待機列から外す（処理中のものはキャンセルを使う）。外したファイルのパスを返す。"""
        with self._lock:
            for i, req in enumerate(self._file_queue):
                if req["id"] == job_id:
                    del self._file_queue[i]
                    break
            else:
                raise KeyError("待機中のファイルが見つかりません（処理が始まったか、終わっています）")
            self._save_queue()
        self.emit({"type": "file_removed", "job_id": job_id, "path": str(req["info"].path)})
        return str(req["info"].path)

    def file_queue(self) -> List[dict]:
        """処理中と待機中のファイル（画面を開き直したとき用）。"""
        out = []
        job = self.file_job
        if job is not None:
            out.append({"job_id": job.job_id, "name": getattr(job, "name", ""), "record_id": job.pipeline.record.id,
                        "status": "held" if not job._run_ok.is_set() else "processing", "resume": bool(job.start),
                        "percent": round(job.position / job.info.duration * 100, 1) if job.info.duration else 0.0})
        with self._lock:
            out += [{"job_id": r["id"], "name": r["name"], "status": "waiting", "resume": bool(r.get("resume_record"))}
                    for r in self._file_queue]
        return out

    def wait_file(self, timeout: Optional[float] = None) -> None:
        while True:
            t = self._file_thread
            if t is None or not t.is_alive():
                if not self._file_queue or self._closing:
                    return
                self._start_next_file()
                continue
            t.join(timeout)

    # --- 履歴の操作 ---
    def retranslate(self, utterance_id: str, language: Optional[str] = None, text: Optional[str] = None) -> str:
        """言語の修正・原文の修正後に、その文から再翻訳する（TR-01, T05）。"""
        u = self.store.utterance(utterance_id)
        lang = language or u["language"]
        new_text = text if text is not None else u["text"]
        self.store.update_utterance(u["id"], language=lang, text=new_text, lang_uncertain=0)
        rec = self.store.record(u["record_id"])
        tgt = other_language(lang)
        p = self._pipeline(rec, {})
        p.next_section = 10**9  # 閉じた区間として出力し直す
        job = TranslateJob(u["id"], u["source"], new_text, lang, tgt, 10**6, True, rec.id, u["section"])
        if not p.translate(job):
            raise RuntimeError("翻訳に失敗しました")
        self.writer.write_full(rec.id)
        return self.store.utterance(u["id"])["id"]

    def rerun_summary(self, record_id: str, section: Optional[int] = None) -> int:
        """失敗・未作成の要約だけを（または指定区間を）再実行の待ち行列に入れる。"""
        rec = self.store.record(record_id)
        n = 0
        for s in self.store.sections(rec.id):
            if section is not None and s["idx"] != section:
                continue
            if section is None and s["summary_status"] in ("done", "pending", "running", "none"):
                continue
            if not self.store.utterances(rec.id, s["idx"]):
                continue
            self.store.set_summary(rec.id, s["idx"], "pending")
            n += 1
        self.summaries.kick()
        return n

    def export(self, record_id: str) -> List[Path]:
        return self.writer.rewrite_all(self.store.record(record_id).id)

    def delete_preview(self, record_id: str) -> List[Path]:
        """削除前に対象の生成ファイルを表示する。入力元の録音ファイルは対象外。"""
        return self.writer.files_for(self.store.record(record_id))

    def delete(self, record_id: str) -> List[Path]:
        # 要約などの書き出しと重なると、Windows では書き込み中のファイルを消せずに失敗する
        with self.writer.lock:
            rec = self.store.record(record_id)
            files = self.writer.files_for(rec)
            for f in files:
                f.unlink(missing_ok=True)
            try:
                Path(rec.folder).rmdir()
            except OSError:
                pass
            self.writer.remove_empty_day(Path(rec.folder).parent)
            self.store.delete_record(rec.id)
        return files

    # --- 日付ごとのフォルダー ---
    def _day_folder(self, rec) -> Path:
        """録音した日に合わせた、記録のフォルダーの場所（いまの保存先の中で日付だけを変える）。"""
        parent = Path(rec.folder).parent
        if is_day_folder(parent) and parent != self.settings.records_path():
            parent = parent.parent
        return dated_folder(parent, datetime.fromisoformat(self.recorded_span(rec)["start"]), rec.id)

    def organize_preview(self) -> List[dict]:
        """録音した日のフォルダーに入っていない記録（以前の版の記録など）。処理中・フォルダーのない記録は除く。"""
        out = []
        for rec in self.store.records(limit=1_000_000):
            if rec.status in ("processing", "held", "running", "paused") or not Path(rec.folder).is_dir():
                continue
            dest = self._day_folder(rec)
            if Path(rec.folder) != dest:
                out.append({"id": rec.id, "name": rec.name, "from": rec.folder, "to": str(dest)})
        return out

    def organize_apply(self) -> dict:
        """これまでの記録を、録音した日のフォルダーへ移す。移せない記録は元の場所に残す。"""
        moved, failed = [], []
        for x in self.organize_preview():
            try:
                self.writer.move(x["id"], Path(x["to"]))
                moved.append(x["id"])
            except Exception as e:  # noqa: BLE001  1 件の失敗で止めない
                diag.error(f"記録のフォルダーを移せません: {type(e).__name__}: {e}")
                failed.append({"id": x["id"], "name": x["name"], "error": str(e)})
        return {"moved": moved, "failed": failed}

    def rename_speakers(self, record_id: str, names: Dict[str, str]) -> dict:
        """話者分離の「話者1」などに名前を付け、本文のファイルを出力し直す（空欄は「話者N」に戻す）。"""
        rec = self.store.record(record_id)
        known = {str(u["speaker"]) for u in self.store.utterances(rec.id) if u["speaker"]}
        clean: Dict[str, str] = {}
        for k, v in (names or {}).items():
            k = str(k)
            if k not in known:
                raise ValueError(f"この記録に話者{k} はいません")
            v = " ".join(str(v or "").split())
            if len(v) > 40:
                raise ValueError("話者の名前は 40 文字までです")
            if v:
                clean[k] = v
        settings = dict(rec.settings)
        settings["speaker_names"] = clean
        me = settings.get("me") or {}
        if me.get("auto") and clean.get(str(me["speaker"])) != rec.settings.get("speaker_names", {}).get(str(me["speaker"])):
            # 自動で付けた名前を直した。分け直しても、この記録には自動で付けない
            settings["me"] = {"off": True}
        self.store.update_record(rec.id, settings_json=json.dumps(settings, ensure_ascii=False))
        self.writer.rewrite_all(rec.id)
        return self.record_detail(rec.id)

    # --- 話者の付け直し ---
    def _speakers_found(self, rec, turns, voices: dict, model: str, resumed: bool) -> None:
        """ファイルの話者の判別が済んだとき（文字起こしの前）。"""
        if resumed:
            self._relabel(rec, turns, voices, model)
            return
        self.store.set_speaker_voices(rec.id, voices, model)
        settings = dict(rec.settings)
        if self._name_me(settings, voices, model):
            rec.settings = settings
            self.store.update_record(rec.id, settings_json=json.dumps(settings, ensure_ascii=False))

    # --- 自分の声 ---
    def _name_me(self, settings: dict, voices: dict, model: str) -> bool:
        """登録した自分の声に十分近い話者に、自分の名前を付ける。手で付けた名前は変えない。"""
        from .myvoice import find_me

        names = dict(settings.get("speaker_names") or {})
        if (settings.get("me") or {}).get("off") or self.settings.my_name in names.values():
            return False
        found = find_me(voices, [v["vec"] for v in self.store.my_voices() if v["model"] == model])
        if found is None or names.get(str(found[0])):
            return False
        names[str(found[0])] = self.settings.my_name
        settings["speaker_names"] = names
        settings["me"] = {"speaker": found[0], "score": round(found[1], 2), "auto": True}
        return True

    def my_voice_state(self) -> dict:
        return {"name": self.settings.my_name,
                "voices": [{k: v[k] for k in ("id", "label", "seconds", "created_at")} for v in self.store.my_voices()]}

    def my_voice_add(self, record_id: str, speaker: int) -> dict:
        """記録の中の話者の声を自分として登録し、この記録の話者にも名前を付ける。"""
        from .myvoice import MAX_SAMPLES, MIN_SECONDS, UNLIKE, similarity

        rec = self.store.record(record_id)
        if rec.status in ("processing", "held", "running", "paused") or self.regrouping():
            raise RuntimeError("処理が終わってから登録してください")
        voice = next((v for v in self.store.speaker_voices(rec.id) if v["speaker"] == int(speaker)), None)
        if voice is None:
            raise ValueError("この記録には声の特徴がありません。「話者を分け直す」のあとで登録してください")
        if voice["seconds"] < MIN_SECONDS:
            raise ValueError(f"この話者の声は短すぎます。1 人で {MIN_SECONDS:.0f} 秒以上話している録音で登録してください")
        near = similarity(voice["vec"], [v["vec"] for v in self.store.my_voices()
                                         if v["model"] == voice["model"] and v["record_id"] != rec.id])
        self.store.add_my_voice(rec.id, rec.name, voice["seconds"], voice["model"], voice["vec"], MAX_SAMPLES)
        name = self.settings.my_name
        settings = dict(rec.settings)
        old = settings.get("me") or {}
        names = {k: n for k, n in (settings.get("speaker_names") or {}).items()
                 if n != name and not (old.get("auto") and k == str(old["speaker"]))}
        names[str(int(speaker))] = name
        settings["speaker_names"] = names
        settings["me"] = {"speaker": int(speaker), "auto": False}
        self.store.update_record(rec.id, settings_json=json.dumps(settings, ensure_ascii=False))
        self.writer.rewrite_all(rec.id)
        return {**self.my_voice_state(), "unlike": near is not None and near < UNLIKE}

    def my_voice_remove(self, voice_id: int) -> dict:
        self.store.remove_my_voice(voice_id)
        return self.my_voice_state()

    def my_voice_clear(self) -> dict:
        self.store.clear_voices()
        return self.my_voice_state()

    def _relabel(self, rec, turns, voices: Optional[dict] = None, model: str = "") -> int:
        """記録の発話に話者を付け直し、ファイルを出力し直す。付けた名前は、いちばん長く重なる新しい番号に引き継ぐ。"""
        from .diarize import assign

        old_names = dict(rec.settings.get("speaker_names", {}))
        me = rec.settings.get("me") or {}
        if me.get("auto"):  # 自動で付けた自分の名前は引き継がず、声で判定し直す
            old_names.pop(str(me["speaker"]), None)
        votes: Dict[int, Dict[str, float]] = {}
        new: Dict[str, Optional[int]] = {}
        for u in self.store.utterances(rec.id):
            spk = assign(turns, u["t_start"], u["t_end"])
            new[u["id"]] = spk
            if spk and u["speaker"]:
                v = votes.setdefault(spk, {})
                name = str(old_names.get(str(u["speaker"])) or "")
                v[name] = v.get(name, 0.0) + u["t_end"] - u["t_start"]
        self.store.set_speakers(rec.id, new)
        names = {str(k): max(v, key=v.get) for k, v in votes.items()}
        settings = dict(rec.settings)
        settings["speaker_names"] = {k: n for k, n in names.items() if n}
        if not me.get("off"):
            settings.pop("me", None)
        self.store.set_speaker_voices(rec.id, voices or {}, model)
        self._name_me(settings, voices or {}, model)
        rec.settings = settings
        self.store.update_record(rec.id, settings_json=json.dumps(settings, ensure_ascii=False))
        self.writer.rewrite_all(rec.id)
        return len({s for s in new.values() if s})

    def regrouping(self) -> bool:
        t = self._regroup_thread
        return t is not None and t.is_alive()

    def regroup_speakers(self, record_id: str, speakers: int = 0, max_speakers: int = 0,
                         path: Optional[str] = None, wait: bool = False,
                         on_done: Optional[Callable[[], None]] = None) -> dict:
        """処理済みのファイルの記録で、話者だけを判別し直す（文字起こしの本文は変えない）。
        path: 元の録音ファイル（省略時は記録したときの場所）。"""
        self._check_speakers(speakers, max_speakers)
        rec = self.store.record(record_id)
        if rec.kind != "file":
            raise ValueError("ファイルの記録だけ話者を分け直せます")
        source = Path(path or rec.source_path or "")
        if not source.is_file():
            raise ValueError("元の録音ファイルが見つかりません。ファイルを選んでください")
        info = probe(source)
        if rec.duration and info.duration and abs(info.duration - rec.duration) > max(1.0, rec.duration * 0.002):
            raise ValueError(f"録音の長さが違います（記録 {rec.duration:.0f} 秒、選んだファイル {info.duration:.0f} 秒）。"
                             "元の録音ファイルを選んでください")
        factory = self._diarizer_factory_for({"diarize": True})
        if factory is None:
            raise ValueError("話者分離のモデルが未導入です（「モデル」で取得できます）")
        with self._lock:
            if self._closing:
                raise RuntimeError("終了処理中です")
            if self.busy():
                raise RuntimeError("記録中・処理中のものが終わってから実行してください")
            self._regroup_cancel.clear()
            t = threading.Thread(target=self._regroup, name="regroup", daemon=True,
                                 args=(rec.id, info, factory, int(speakers), int(max_speakers), on_done))
            self._regroup_thread = t
            t.start()
        if wait:
            t.join()
        return {"record_id": rec.id}

    def cancel_regroup(self) -> None:
        self._regroup_cancel.set()

    def _regroup(self, rid: str, info: AudioInfo, factory, speakers: int, max_speakers: int, on_done) -> None:
        import numpy as np

        from .audio_io import iter_pcm

        stop = self._regroup_cancel
        ev = {"type": "regroup", "record_id": rid}
        last = [-1]
        self.summaries.hold(True, "話者の判別を優先", key="regroup")

        def progress(frac: float) -> bool:
            while self.live is not None and self.live.state != "stopped" and not stop.is_set():
                stop.wait(0.5)  # ライブ記録を優先する
            pct = int(frac * 100)
            if pct != last[0]:
                last[0] = pct
                self.emit({**ev, "status": "processing", "percent": pct})
            return stop.is_set()

        try:
            progress(0.0)
            blocks = []
            for b in iter_pcm(info.path):
                if stop.is_set():
                    break
                blocks.append(b)
            turns = []
            if blocks and not stop.is_set():
                diarizer = factory()
                turns = diarizer.process(np.concatenate(blocks), speakers, self.settings.diarize_threshold,
                                         progress=progress, max_speakers=max_speakers)
            if stop.is_set():
                self.emit({**ev, "status": "cancelled"})
                return
            if not turns:
                raise RuntimeError("話者を検出できませんでした")
            rec = self.store.record(rid)
            rec.settings = {**rec.settings, "diarization": {"speakers": len({t.speaker for t in turns}),
                                                            "requested": speakers, "max": max_speakers}}
            count = self._relabel(rec, turns, getattr(diarizer, "voices", {}), getattr(diarizer, "voice_model", ""))
            self.emit({**ev, "status": "done", "count": count})
        except Exception as e:  # noqa: BLE001  失敗しても元の話者のまま残る
            diag.error(f"話者の分け直しに失敗: {type(e).__name__}: {e}")
            self.emit({**ev, "status": "failed", "message": str(e)})
        finally:
            self.summaries.hold(False, key="regroup")
            if on_done is not None:
                on_done()

    # --- 録音日時・カレンダー ---
    def set_recorded_at(self, record_id: str, start: Optional[str]) -> dict:
        """ファイルの記録の録音開始日時を直す（空なら「不明」に戻す）。発話の時刻とファイルも直す。"""
        rec = self.store.record(record_id)
        if rec.kind != "file":
            raise ValueError("ライブ記録の日時は記録した時刻のままです（変更できません）")
        settings = dict(rec.settings)
        if start:
            try:
                dt = datetime.fromisoformat(str(start).strip())
            except ValueError:
                raise ValueError("日時は「2024-12-15T14:30」の形で指定してください") from None
            if dt.tzinfo is not None:
                dt = dt.astimezone().replace(tzinfo=None)
            if not datetime(1990, 1, 1) <= dt <= datetime.now() + timedelta(days=1):
                raise ValueError("録音日時が範囲外です")
            from .recdate import RecordingTime

            info = RecordingTime(dt.replace(microsecond=0), "manual").as_dict()
            settings["recorded"] = info
            anchors = [[0.0, info["start"]]]
        else:
            settings.pop("recorded", None)
            anchors = []
        self.store.update_record(rec.id, anchors=anchors, settings_json=json.dumps(settings, ensure_ascii=False))
        rec = self.store.record(rec.id)
        self.store.set_wall_starts(rec.id, {u["id"]: (w.isoformat(timespec="seconds") if (w := rec.wall_for(u["t_start"]))
                                                      else None) for u in self.store.utterances(rec.id)})
        self.writer.rewrite_all(rec.id)
        dest = self._day_folder(rec)
        if rec.status not in ("processing", "held") and Path(rec.folder) != dest:
            try:
                self.writer.move(rec.id, dest)
            except OSError as e:  # ファイルを開いているなど。日時は直し、フォルダーは元のまま
                diag.error(f"記録のフォルダーを移せません: {type(e).__name__}: {e}")
                self.emit({"type": "status", "message": "日時は直しましたが、フォルダーを移せませんでした"
                           "（ファイルを開いていれば閉じて、「設定」の「日付ごとに整理」を押してください）"})
        return self.record_detail(rec.id)

    def recorded_from_name(self, record_id: str) -> dict:
        """処理済みの記録の録音日時を、元のファイル名から決め直す（以前の版で処理した記録など）。"""
        from .recdate import from_filename

        rec = self.store.record(record_id)
        if rec.kind != "file":
            raise ValueError("ファイルの記録だけ決め直せます")
        src = Path(rec.source_path or "")
        dt = from_filename(src.name, upload=src.parent.name == "uploads") if src.name else None
        if dt is None:
            raise ValueError(f"ファイル名（{src.name or '不明'}）から日時が分かりません。「日時を直す」で入力してください")
        self.set_recorded_at(rec.id, dt.isoformat(timespec="seconds"))
        rec = self.store.record(rec.id)
        settings = dict(rec.settings)
        settings["recorded"] = {**settings["recorded"], "source": "filename", "label": "ファイル名"}
        self.store.update_record(rec.id, settings_json=json.dumps(settings, ensure_ascii=False))
        return self.record_detail(rec.id)

    def _name_time(self, rec):
        """記録の元のファイル名から読める録音開始日時（なければ None）。"""
        from .recdate import from_filename

        src = Path(rec.source_path or "")
        return from_filename(src.name, upload=src.parent.name == "uploads") if src.name else None

    def recorded_from_names_preview(self) -> List[dict]:
        """ファイル名から日時を一括で決め直す前の確認用。直す記録と、いまの日時・新しい日時。
        ライブ記録・手で入力した日時・処理中の記録・ファイル名に日時がない記録は対象外。"""
        out = []
        for rec in self.store.records(limit=1_000_000):
            if rec.kind != "file" or rec.status in ("processing", "held", "running"):
                continue
            if (rec.settings.get("recorded") or {}).get("source") == "manual":
                continue
            dt = self._name_time(rec)
            if dt is None:
                continue
            new = dt.isoformat(timespec="seconds")
            cur = self.recorded_span(rec)
            if cur["start"] == new and cur["source"] == "filename":
                continue  # すでにファイル名の日時
            src = Path(rec.source_path)
            shown = re.sub(r"^[0-9a-f]{8}_", "", src.name) if src.parent.name == "uploads" else src.name
            out.append({"id": rec.id, "name": rec.name, "file": shown,
                        "current": cur, "new": new})
        return sorted(out, key=lambda x: x["new"])

    def recorded_from_names_apply(self, ids: Optional[List[str]] = None) -> dict:
        """確認した記録（ids。省略時は確認用の一覧すべて）の録音日時をファイル名から決め直す。"""
        targets = {x["id"] for x in self.recorded_from_names_preview()}
        ids = list(targets) if ids is None else [i for i in ids if i in targets]
        done, failed = [], []
        for rid in ids:
            try:
                self.recorded_from_name(rid)
                done.append(rid)
            except Exception as e:  # noqa: BLE001  1 件の失敗で止めない
                failed.append({"id": rid, "error": str(e)})
        return {"updated": done, "failed": failed}

    def recorded_span(self, rec) -> dict:
        """記録の開始・終了の日時と、その出どころ（カレンダー・履歴の表示用）。"""
        length = rec.duration if rec.duration else rec.position
        if rec.anchors:
            start = rec.wall_for(0.0) or datetime.fromisoformat(rec.anchors[0][1])
            end = rec.wall_for(length or 0.0) or start
            if rec.kind == "live":
                source, label, estimated = "live", "ライブで記録", False
            else:
                r = rec.settings.get("recorded") or {}
                source, label, estimated = r.get("source", "metadata"), r.get("label", ""), bool(r.get("estimated"))
        else:
            start = datetime.fromisoformat(rec.created_at)
            end = start + timedelta(seconds=length or 0.0)
            source, label, estimated = "processed", "録音日時が不明のため、処理した日時", True
        return {"start": start.isoformat(timespec="seconds"), "end": end.isoformat(timespec="seconds"),
                "source": source, "label": label, "estimated": estimated}

    def history_item(self, rec) -> dict:
        return {"id": rec.id, "name": rec.name, "kind": rec.kind, "created_at": rec.created_at,
                "status": rec.status, "folder": rec.folder, "duration": rec.duration or rec.position,
                "recorded": self.recorded_span(rec)}

    def calendar(self, year: int, month: int) -> List[dict]:
        """その月に録音した（ライブで記録した）記録。録音日時の古い順。"""
        first = datetime(int(year), int(month), 1)
        nxt = datetime(first.year + (first.month == 12), first.month % 12 + 1, 1)
        return self.calendar_range(first, nxt)

    def calendar_range(self, first, nxt) -> List[dict]:
        """[first, nxt) に録音していた記録（週表示など）。日付は「2024-12-15」の文字列でもよい。"""
        first = datetime.fromisoformat(str(first)) if not isinstance(first, datetime) else first
        nxt = datetime.fromisoformat(str(nxt)) if not isinstance(nxt, datetime) else nxt
        if nxt <= first or (nxt - first).days > 62:
            raise ValueError("期間は 62 日以内で指定してください")
        items = []
        for rec in self.store.records(limit=1_000_000):
            item = self.history_item(rec)
            start = datetime.fromisoformat(item["recorded"]["start"])
            end = datetime.fromisoformat(item["recorded"]["end"])
            if start < nxt and (end > first or start >= first):
                items.append(item)
        return sorted(items, key=lambda x: x["recorded"]["start"])

    # --- 画面用 ---
    def record_detail(self, record_id: str) -> dict:
        """履歴画面（UI-03）用。区間ごとの本文・対訳・要約をまとめて返す。"""

        rec = self.store.record(record_id)
        utts = self.store.utterances(rec.id)
        return {
            "id": rec.id, "name": rec.name, "kind": rec.kind, "status": rec.status,
            "created_at": rec.created_at, "folder": rec.folder, "message": rec.message,
            "source_path": rec.source_path, "duration": rec.duration,
            "recorded": self.recorded_span(rec), "resume": self.resume_info(rec),
            "speakers": sorted({u["speaker"] for u in utts if u["speaker"]}),
            "source_exists": bool(rec.source_path and Path(rec.source_path).is_file()),
            "diarization": rec.settings.get("diarization"),
            "speaker_names": rec.settings.get("speaker_names", {}),
            "me": rec.settings.get("me"),
            "voices": {str(v["speaker"]): round(v["seconds"], 1) for v in self.store.speaker_voices(rec.id)},
            "sections": [{
                "idx": s["idx"], "t_start": s["t_start"], "t_end": s["t_end"],
                "range": self.writer.section_range(rec, s["t_start"], s["t_end"]),
                "note": s["note"], "summary_status": s["summary_status"],
                "summary": json.loads(s["summary_json"]) if s["summary_json"] else None,
                "summary_error": s["summary_error"],
            } for s in self.store.sections(rec.id)],
            "utterances": [{
                "id": u["id"], "section": u["section"], "source": u["source"],
                "source_label": speaker_label(rec, u), "speaker": u["speaker"],
                "time": self.writer.time_label(rec, u), "t_start": u["t_start"],
                "text": u["text"], "language": u["language"],
                "language_uncertain": bool(u["lang_uncertain"]),
                "translation": u["tr_text"], "translation_status": u["tr_status"],
            } for u in utts],
        }

    def settings_dict(self) -> dict:
        from dataclasses import asdict

        d = asdict(self.settings)
        d["records_path"] = str(self.settings.records_path())
        return d

    def update_settings(self, values: dict) -> dict:
        """設定の変更は保存し、次回の開始時から反映する（TM-01）。"""
        import copy

        s = copy.deepcopy(self.settings)
        for k, v in values.items():
            s.set_value(k, v)
        if s.records_dir != self.settings.records_dir:
            s.records_dir = check_records_dir(s.records_dir)
        s.save(self.root / "settings.json")
        asr_changed = any(getattr(s, k) != getattr(self.settings, k)
                          for k in ("ja_asr", "ja_model", "whisper_model", "whisper_compute_type", "cpu_threads"))
        self.settings = s
        if asr_changed and not self.reset_models():
            self._asr_stale = True  # 記録中なので、次の開始時に読み込み直す
        self.text_rules.update(s)  # 用語集・置換リストは実行中の記録にも次の発話から反映する
        return self.settings_dict()

    # --- 復旧 ---
    def recover(self) -> List[str]:
        """異常終了した記録の確定済み本文を出力し直し、「未完了」とする。"""
        ids = self.store.recover()
        for rid in ids:
            rec = self.store.record(rid)
            closed = {s["idx"] for s in self.store.sections(rid)}
            last_t = max([rec.position] + [u["t_end"] for u in self.store.utterances(rid)])
            last = max([last_section_index(last_t, rec.interval_sec)] + self.store.utterance_sections(rid))
            for idx in range(1, last + 1):
                if idx in closed:
                    continue
                n = len(self.store.utterances(rid, idx))
                t0 = (idx - 1) * rec.interval_sec
                t1 = min(idx * rec.interval_sec, max(last_t, t0))
                self.store.close_section(rid, idx, t0, t1, None if n else "発話なし",
                                         "pending" if n else "none")
                self.writer.write_section(rid, idx)
            self.writer.write_full(rid)
            self.store.update_record(rid, status="incomplete",
                                     message="異常終了から復旧しました（メモリ上の未確定音声は復旧できません）")
            self.emit({"type": "recovered", "record_id": rid})
        return ids

    def close(self) -> None:
        """アプリを閉じる。処理中のファイルは確定分を保存して止め、待機列と一緒に次回へ引き継ぐ。"""
        self._closing = True
        self._regroup_cancel.set()
        if self.regrouping():
            self._regroup_thread.join()
        if self.live and self.live.state not in ("stopped",):
            self.live.stop()
        if self.file_job:
            self.file_job.cancel()
        t = self._file_thread
        if t is not None and t.is_alive():
            t.join()
        self._save_queue()
        self.summaries.stop()
        self.store.close()


# --- C# アプリとの接続（標準入出力の JSON Lines） ---------------------------------

def serve(engine_factory: Callable[[Callable[[dict], None]], Engine], stdin=None, stdout=None) -> int:
    """1 行 1 コマンドの JSON を受け取り、イベントを 1 行 1 JSON で返す。

    音声: {"cmd":"audio","source":"mic","pcm16":"<base64 16kHz mono int16 LE>"}
    """
    if stdin is None:
        # Windows の既定（cp932）ではなく UTF-8 でやり取りする
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stdout.reconfigure(encoding="utf-8")
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    out_lock = threading.Lock()

    def emit(ev: dict) -> None:
        with out_lock:
            stdout.write(json.dumps(ev, ensure_ascii=False, default=str) + "\n")
            stdout.flush()

    engine = engine_factory(emit)
    emit({"type": "ready", "recovered": engine.recovered})
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        req_id = None
        try:
            msg = json.loads(line)
            req_id = msg.get("id")
            cmd = msg.get("cmd")
            result = _dispatch(engine, cmd, msg)
            if cmd != "audio":
                emit({"type": "ok", "id": req_id, "cmd": cmd, "result": result})
            if cmd == "shutdown":
                break
        except Exception as e:  # noqa: BLE001
            emit({"type": "error", "id": req_id, "kind": "command", "message": str(e)})
    engine.close()
    return 0


def _dispatch(engine: Engine, cmd: str, m: dict):
    if cmd == "audio":
        pcm = np.frombuffer(base64.b64decode(m["pcm16"]), dtype="<i2").astype(np.float32) / 32768.0
        engine.live.feed(m["source"], pcm, m.get("t"))
        return None
    if cmd == "start_live":
        s = engine.start_live(m.get("mode", "both"), m.get("name"), m.get("directions"))
        return {"record_id": s.pipeline.record.id, "folder": s.pipeline.record.folder}
    if cmd == "pause":
        engine.live.pause()
        return None
    if cmd == "resume":
        engine.live.resume()
        return None
    if cmd == "stop_live":
        return engine.stop_live()
    if cmd == "mute":
        engine.live.mute(m["source"], bool(m.get("on", True)))
        return None
    if cmd == "set_direction":
        engine.check_models([m["direction"]])
        engine.live.set_direction(m["source"], m["direction"])
        return None
    if cmd == "input_lost":
        engine.live.input_lost(m["source"], m.get("detail", ""))
        return None
    if cmd == "input_restored":
        engine.live.input_restored(m["source"])
        return None
    if cmd == "check_file":
        i = engine.check_file(m["path"])
        return {"duration": i.duration, "codec": i.codec, "container": i.container}
    if cmd == "add_file":
        return engine.add_file(m["path"], m.get("name"), m.get("direction"),
                               diarize=m.get("diarize"), speakers=int(m.get("speakers") or 0),
                               max_speakers=int(m.get("max_speakers") or 0))
    if cmd == "regroup_speakers":
        return engine.regroup_speakers(m["record_id"], int(m.get("speakers") or 0),
                                       int(m.get("max_speakers") or 0), m.get("path"))
    if cmd == "cancel_regroup":
        return engine.cancel_regroup()
    if cmd == "rename_speakers":
        return engine.rename_speakers(m["record_id"], m.get("names") or {})
    if cmd == "my_voice_state":
        return engine.my_voice_state()
    if cmd == "my_voice_add":
        return engine.my_voice_add(m["record_id"], int(m["speaker"]))
    if cmd == "my_voice_remove":
        return engine.my_voice_remove(int(m["id"]))
    if cmd == "my_voice_clear":
        return engine.my_voice_clear()
    if cmd == "cancel_file":
        return engine.cancel_file(all=bool(m.get("all")))
    if cmd == "remove_queued":
        return engine.remove_queued(m["job_id"])
    if cmd == "file_queue":
        return engine.file_queue()
    if cmd == "history":
        return [engine.history_item(r) for r in engine.store.records(m.get("query"))]
    if cmd == "calendar":
        if m.get("start"):
            return engine.calendar_range(m["start"], m["end"])
        return engine.calendar(m["year"], m["month"])
    if cmd == "organize_preview":
        return engine.organize_preview()
    if cmd == "organize_apply":
        return engine.organize_apply()
    if cmd == "resume_file":
        return engine.resume_file(m["record_id"])
    if cmd == "recorded_from_name":
        return engine.recorded_from_name(m["record_id"])
    if cmd == "recorded_from_names_preview":
        return engine.recorded_from_names_preview()
    if cmd == "recorded_from_names_apply":
        return engine.recorded_from_names_apply(m.get("ids"))
    if cmd == "set_recorded_at":
        return engine.set_recorded_at(m["record_id"], m.get("start"))
    if cmd == "retranslate":
        return engine.retranslate(m["utterance_id"], m.get("language"), m.get("text"))
    if cmd == "rerun_summary":
        return engine.rerun_summary(m["record_id"], m.get("section"))
    if cmd == "export":
        return [str(p) for p in engine.export(m["record_id"])]
    if cmd == "delete_preview":
        return [str(p) for p in engine.delete_preview(m["record_id"])]
    if cmd == "delete":
        return [str(p) for p in engine.delete(m["record_id"])]
    if cmd == "record":
        return engine.record_detail(m["record_id"])
    if cmd == "settings_get":
        return engine.settings_dict()
    if cmd == "settings_set":
        return engine.update_settings(m.get("values") or {})
    if cmd == "models":
        from .models import status

        return status(engine.settings)
    if cmd == "models_import":
        from .models import import_from

        done = import_from(engine.settings, Path(m["path"]), log=lambda msg: engine.emit({"type": "status", "message": msg}))
        engine.reset_models()
        return done
    if cmd == "models_reload":
        engine.reset_models()
        return None
    if cmd == "status":
        live = engine.live
        return {"live": live.state if live else "stopped",
                "file": engine.file_job.pipeline.record.id if engine.file_job else None,
                "queued_files": len(engine._file_queue),
                "pending_summaries": engine.store.pending_summaries()}
    if cmd == "shutdown":
        return None
    raise ValueError(f"不明なコマンド: {cmd}")
