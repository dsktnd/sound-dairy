"""区間ごとのローカル要約（OUT-03）と、その待ち行列の処理。

- 日英の確定原文だけを材料にする（訳文は使わないので重複して数えない）。
- 「要点」「決定事項」「対応事項」「未決事項」を日本語で作り、根拠の時刻を添える。
- 本文に存在しない時刻の参照は捨てる。長文は分割して要約し、最後に統合する。
- 待ち行列は内部履歴に保存されるため、再起動後は未完了分だけを自動で再開する。
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional, Protocol, Sequence, Tuple

from .output import SUMMARY_KEYS, RecordWriter, speaker_label
from .store import Store


class LLM(Protocol):
    def complete(self, system: str, user: str) -> str: ...


SYSTEM_PROMPT = """あなたは会議記録の要約担当です。与えられた発言だけを根拠に、日本語で要約します。
次の規則を必ず守ってください。
- 出力は JSON のみ。キーは "要点", "決定事項", "対応事項", "未決事項"。各値は {"text": 文字列, "times": [根拠の時刻]} の配列。
- times には、根拠となった発言の [ ] 内の時刻を、そのままの表記で入れる。
- 決定事項には、合意・決定したと明確に分かるものだけを入れる。提案や検討中のものは未決事項に入れる。
- 発言にない話者名・担当者・期限を推測で補わない。担当者が分からない場合は「担当者名は不明」と書く。
- 該当するものがない項目は空の配列にする。英語の発言も日本語で要約する。"""

MERGE_PROMPT = """以下は同じ会議区間を分割して作った要約の JSON です。重複をまとめて 1 つの JSON に統合してください。
キーと形式、times の値はそのまま保ち、新しい事実や時刻を加えないでください。"""


def _extract_json(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        raise ValueError("要約の出力に JSON がありません")
    return json.loads(m.group(0))


def normalize(raw: dict, valid_times: Sequence[str]) -> Dict[str, List[dict]]:
    """形式を整え、本文にない時刻を捨てる。"""
    valid = set(valid_times)
    out: Dict[str, List[dict]] = {}
    for key in SUMMARY_KEYS:
        items = []
        for it in raw.get(key) or []:
            if isinstance(it, str):
                it = {"text": it, "times": []}
            text = str(it.get("text", "")).strip()
            if not text:
                continue
            times = [str(t).strip("[] ") for t in (it.get("times") or [])]
            items.append({"text": text, "times": [t for t in times if t in valid]})
        out[key] = items
    return out


class SectionSummarizer:
    def __init__(self, llm: LLM, chunk_chars: int = 6000):
        self.llm = llm
        self.chunk_chars = chunk_chars

    def summarize(self, lines: List[Tuple[str, str, str]]) -> Dict[str, List[dict]]:
        """lines: [(時刻, 入力元ラベル, 原文)]"""
        texts = [f"[{t}] {src}: {txt}" for t, src, txt in lines]
        times = [t for t, _, _ in lines]
        chunks: List[List[str]] = [[]]
        size = 0
        for s in texts:
            if size + len(s) > self.chunk_chars and chunks[-1]:
                chunks.append([])
                size = 0
            chunks[-1].append(s)
            size += len(s) + 1
        parts = [normalize(_extract_json(self.llm.complete(SYSTEM_PROMPT, "\n".join(c))), times)
                 for c in chunks]
        if len(parts) == 1:
            return parts[0]
        try:
            merged = self.llm.complete(MERGE_PROMPT, json.dumps(parts, ensure_ascii=False))
            return normalize(_extract_json(merged), times)
        except Exception:  # noqa: BLE001  統合に失敗したら連結で代用
            return {k: [it for p in parts for it in p[k]] for k in SUMMARY_KEYS}


class LlamaCppLLM:
    """llama.cpp（llama-cpp-python）で GGUF モデルを CPU 実行する。"""

    def __init__(self, model_path: Path, n_ctx: int = 8192, n_threads: int = 0):
        try:
            from llama_cpp import Llama
        except ImportError as e:
            raise RuntimeError(
                "要約には llama-cpp-python が必要です（pip install 'sound-dairy[summary]'）"
            ) from e
        if not Path(model_path).exists():
            raise FileNotFoundError(f"要約モデルがありません: {model_path}")
        self._llm = Llama(model_path=str(model_path), n_ctx=n_ctx, n_threads=n_threads or None,
                          verbose=False)

    def complete(self, system: str, user: str) -> str:
        res = self._llm.create_chat_completion(
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": user + "\n/no_think"}],
            temperature=0.2,
            max_tokens=1500,
            response_format={"type": "json_object"},
        )
        return res["choices"][0]["message"]["content"]


class SummaryService:
    """要約の待ち行列を順に処理するバックグラウンド処理。本文の保存より優先度は低い。"""

    def __init__(self, store: Store, writer: RecordWriter, llm_factory: Callable[[], LLM],
                 emit: Callable[[dict], None]):
        self.store = store
        self.writer = writer
        self.llm_factory = llm_factory
        self.emit = emit
        self._llm: Optional[LLM] = None
        self._wake = threading.Event()
        self._held = threading.Event()  # set の間は保留
        self._holds: set = set()  # 保留の理由（live / file / regroup）。すべてなくなったら再開
        self._hold_lock = threading.Lock()
        self._stop = threading.Event()
        self._idle = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="summary", daemon=True)
        self._thread.start()
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=5)

    def kick(self) -> None:
        self._wake.set()

    def hold(self, on: bool, reason: str = "", key: str = "live") -> None:
        with self._hold_lock:
            (self._holds.add if on else self._holds.discard)(key)
            on = bool(self._holds)
            self._apply_hold(on, reason)

    def _apply_hold(self, on: bool, reason: str) -> None:
        if on and not self._held.is_set():
            self._held.set()
            self.emit({"type": "summary_held", "reason": reason})
        elif not on and self._held.is_set():
            self._held.clear()
            self.emit({"type": "summary_resumed"})
            self._wake.set()

    @property
    def held(self) -> bool:
        return self._held.is_set()

    def wait_idle(self, timeout: Optional[float] = None) -> bool:
        """待ち行列が空になるまで待つ（CLI・試験用）。"""
        import time

        end = None if timeout is None else time.monotonic() + timeout
        while self.store.pending_summaries() > 0 or not self._idle.is_set():
            if self._held.is_set():
                return False
            if end is not None and time.monotonic() > end:
                return False
            self._wake.set()
            time.sleep(0.05)
        return True

    def _run(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(timeout=2.0)
            self._wake.clear()
            while not self._stop.is_set() and not self._held.is_set():
                self._idle.clear()
                job = self.store.claim_summary_job()
                if job is None:
                    break
                self.run_job(job["record_id"], job["idx"])
            self._idle.set()

    def _deleted(self, record_id: str) -> bool:
        try:
            self.store.record(record_id)
            return False
        except KeyError:
            return True

    def run_job(self, record_id: str, idx: int) -> bool:
        try:
            rec = self.store.record(record_id)
        except KeyError:  # 始める直前に記録が削除された
            return False
        utts = self.store.utterances(record_id, idx)
        if not utts:
            self.store.set_summary(record_id, idx, "none")
            return True
        lines = [(RecordWriter.time_label(rec, u), speaker_label(rec, u), u["text"])
                 for u in utts]
        self.emit({"type": "summary_started", "record_id": record_id, "section": idx})
        try:
            if self._llm is None:
                self._llm = self.llm_factory()
            summary = SectionSummarizer(self._llm).summarize(lines)
            self.store.set_summary(record_id, idx, "done", summary=summary)
            path = self.writer.write_summary(record_id, idx)
            self.emit({"type": "summary_done", "record_id": record_id, "section": idx, "path": str(path)})
            return True
        except Exception as e:  # noqa: BLE001  失敗しても本文は保持し、後から再実行できる
            if self._deleted(record_id):  # 要約を作っているあいだに記録が削除された
                return False
            self.store.set_summary(record_id, idx, "failed", error=str(e))
            self.emit({"type": "summary_failed", "record_id": record_id, "section": idx, "error": str(e)})
            return False
