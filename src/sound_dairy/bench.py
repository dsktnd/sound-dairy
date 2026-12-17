"""音声認識の速さと精度の計測（`sound-dairy bench`）。

同じ音声を複数の認識方式で処理し、モデルの読み込み時間、処理時間（音声の何倍速か）、発話ごとの待ち時間、
文字誤り率（CER: 句読点・空白を除いて比べる）を出す。製品と同じ認識部品（asr.py・asr_ja.py）を使う。

音声: Google FLEURS（CC BY 4.0）の日本語テストデータ、または「音声ファイルと同名の .txt」を置いたフォルダー。
"""

from __future__ import annotations

import csv
import json
import statistics
import tarfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import numpy as np

from .settings import SAMPLE_RATE
from .textfix import normalize


@dataclass
class Utterance:
    id: str
    audio: np.ndarray
    reference: str

    @property
    def seconds(self) -> float:
        return len(self.audio) / SAMPLE_RATE


def edit_distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
        prev = cur
    return prev[-1]


def cer(refs: List[str], hyps: List[str]) -> float:
    """全発話をまとめた文字誤り率。表記の比較は NFKC・句読点と空白を除いた上で行う。"""
    errors = total = 0
    for r, h in zip(refs, hyps):
        r, h = normalize(r), normalize(h)
        errors += edit_distance(r, h)
        total += len(r)
    return errors / total if total else 0.0


def _decode(path: Path) -> np.ndarray:
    from .audio_io import iter_pcm

    return np.concatenate(list(iter_pcm(path)) or [np.zeros(0, np.float32)])


def load_folder(folder: Path, limit: int = 0) -> List[Utterance]:
    out = []
    for txt in sorted(Path(folder).glob("*.txt")):
        audio = next((p for p in txt.parent.glob(txt.stem + ".*") if p.suffix.lower() != ".txt"), None)
        if audio is None:
            continue
        out.append(Utterance(txt.stem, _decode(audio), txt.read_text(encoding="utf-8").strip()))
        if limit and len(out) >= limit:
            break
    return out


def load_fleurs(lang: str = "ja_jp", split: str = "test", limit: int = 30, cache: Optional[Path] = None) -> List[Utterance]:
    """FLEURS の音声と書き起こし（raw transcription）を取得する。取得にはネットワークが必要。"""
    from huggingface_hub import hf_hub_download

    tsv = Path(hf_hub_download("google/fleurs", f"data/{lang}/{split}.tsv", repo_type="dataset", cache_dir=cache))
    tar = Path(hf_hub_download("google/fleurs", f"data/{lang}/audio/{split}.tar.gz", repo_type="dataset", cache_dir=cache))
    rows = {}
    with open(tsv, encoding="utf-8", newline="") as f:
        for row in csv.reader(f, delimiter="\t", quoting=csv.QUOTE_NONE):
            if len(row) >= 3:
                rows.setdefault(row[1], row[2])  # file name → raw transcription
    work = Path(cache or tsv.parent) / f"fleurs-{lang}-{split}"
    work.mkdir(parents=True, exist_ok=True)
    out: List[Utterance] = []
    with tarfile.open(tar) as tf:
        for m in tf:
            name = Path(m.name).name
            if not m.isfile() or name not in rows:
                continue
            dest = work / name
            if not dest.exists():
                with tf.extractfile(m) as src:
                    dest.write_bytes(src.read())
            out.append(Utterance(name, _decode(dest), rows[name]))
            if limit and len(out) >= limit:
                break
    return out


@dataclass
class EngineResult:
    name: str
    load_sec: float = 0.0
    audio_sec: float = 0.0
    proc_sec: float = 0.0
    latencies: List[float] = field(default_factory=list)
    hyps: List[str] = field(default_factory=list)
    cer: float = 0.0
    error: Optional[str] = None

    def summary(self) -> dict:
        rtf = self.proc_sec / self.audio_sec if self.audio_sec else 0.0
        return {
            "engine": self.name, "error": self.error, "load_sec": round(self.load_sec, 2),
            "audio_sec": round(self.audio_sec, 1), "proc_sec": round(self.proc_sec, 2),
            "rtf": round(rtf, 4), "x_realtime": round(1 / rtf, 1) if rtf else None,
            "latency_median_sec": round(statistics.median(self.latencies), 3) if self.latencies else None,
            "latency_max_sec": round(max(self.latencies), 3) if self.latencies else None,
            "cer": round(self.cer, 4),
        }


def make_engine(spec: str, models_dir: Optional[Path] = None, threads: int = 0) -> Tuple[str, Callable[[], object], bool]:
    """"whisper:small"、"whisper:small:beam1"、"sherpa:<フォルダー>" から (表示名, 作り方, 速い設定か) を返す。"""
    kind, _, rest = spec.partition(":")
    if kind == "whisper":
        model, _, opt = rest.partition(":")
        model = model or "small"
        fast = opt == "beam1"
        local = (models_dir / f"faster-whisper-{model}") if models_dir else None
        arg = str(local) if local and (local / "model.bin").exists() else model

        def factory():
            from .asr import WhisperAsr

            return WhisperAsr(arg, cpu_threads=threads)

        return f"Whisper {model}（{'beam 1' if fast else 'beam 5'}）", factory, fast
    if kind == "sherpa":
        folder = Path(rest)
        if not folder.is_absolute() and models_dir is not None and (models_dir / rest).exists():
            folder = models_dir / rest

        def factory():
            from .asr_ja import SherpaJaAsr

            return SherpaJaAsr(folder, threads=threads)

        return f"{folder.name}（sherpa-onnx）", factory, True
    raise ValueError(f"不明な認識方式: {spec}（whisper:<モデル>[:beam1] か sherpa:<フォルダー>）")


def run_engine(spec: str, utts: List[Utterance], models_dir: Optional[Path] = None, threads: int = 0,
               log=print) -> EngineResult:
    name, factory, fast = make_engine(spec, models_dir, threads)
    res = EngineResult(name)
    try:
        t0 = time.perf_counter()
        asr = factory()
        res.load_sec = time.perf_counter() - t0
        # 1 回目は読み込みの続き（キャッシュ・スレッドの準備）を含むので、短い音で温めてから測る
        asr.transcribe(utts[0].audio[: SAMPLE_RATE * 2], language="ja", fast=fast)
        for u in utts:
            t = time.perf_counter()
            r = asr.transcribe(u.audio, language="ja", fast=fast)
            dt = time.perf_counter() - t
            res.latencies.append(dt)
            res.proc_sec += dt
            res.audio_sec += u.seconds
            res.hyps.append(r.text)
        res.cer = cer([u.reference for u in utts], res.hyps)
    except Exception as e:  # noqa: BLE001  1 つの方式の失敗で計測全体を止めない
        res.error = f"{type(e).__name__}: {e}"
        log(f"  失敗: {name}: {res.error}")
    return res


def to_markdown(results: List[EngineResult], utts: List[Utterance], meta: dict) -> str:
    lines = [f"## 音声認識の計測（{meta.get('dataset', '')}、{len(utts)} 発話・計 {sum(u.seconds for u in utts):.0f} 秒）", ""]
    if meta.get("machine"):
        lines += [f"計測環境: {meta['machine']}", ""]
    lines += ["| 方式 | 読み込み | 処理時間 | 速さ | 発話あたり（中央値 / 最大） | CER |", "|---|---:|---:|---:|---:|---:|"]
    for r in results:
        s = r.summary()
        if r.error:
            lines.append(f"| {r.name} | 失敗: {r.error[:80]} | | | | |")
            continue
        lines.append(f"| {r.name} | {s['load_sec']} 秒 | {s['proc_sec']} 秒 | {s['x_realtime']} 倍速 | "
                     f"{s['latency_median_sec']} / {s['latency_max_sec']} 秒 | {s['cer'] * 100:.1f}% |")
    lines += ["", "CER: 文字誤り率（低いほど正確）。NFKC に揃え、句読点と空白を除いて比べた値。", "",
              "### 認識結果の例", ""]
    for i, u in enumerate(utts[:3]):
        lines.append(f"- 正解: {u.reference}")
        for r in results:
            if not r.error and i < len(r.hyps):
                lines.append(f"  - {r.name}: {r.hyps[i]}")
    return "\n".join(lines) + "\n"


def run(engines: List[str], utts: List[Utterance], models_dir: Optional[Path], threads: int, meta: dict,
        out_json: Optional[Path] = None, out_md: Optional[Path] = None, log=print) -> List[EngineResult]:
    if not utts:
        raise RuntimeError("計測する音声がありません")
    log(f"音声 {len(utts)} 件（計 {sum(u.seconds for u in utts):.0f} 秒）")
    results = []
    for spec in engines:
        log(f"計測中: {spec}")
        r = run_engine(spec, utts, models_dir, threads, log)
        results.append(r)
        log("  " + json.dumps(r.summary(), ensure_ascii=False))
    md = to_markdown(results, utts, meta)
    log(md)
    if out_json:
        out_json.write_text(json.dumps({"meta": meta, "results": [
            {**r.summary(), "hyps": r.hyps} for r in results],
            "references": [u.reference for u in utts]}, ensure_ascii=False, indent=2), encoding="utf-8")
    if out_md:
        out_md.write_text(md, encoding="utf-8")
    return results
