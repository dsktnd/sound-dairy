"""日英翻訳（OPUS-MT を CTranslate2 形式に変換したモデルを CPU で実行）。"""

from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Dict, List, Protocol, Tuple


class Translator(Protocol):
    def translate(self, text: str, src: str, tgt: str) -> str: ...


_SPLIT = {
    "ja": re.compile(r"(?<=[。！？!?])"),
    "en": re.compile(r"(?<=[.!?])\s+"),
}


def split_sentences(text: str, lang: str) -> List[str]:
    parts = [p.strip() for p in _SPLIT.get(lang, _SPLIT["en"]).split(text)]
    return [p for p in parts if p]


class OpusMtTranslator:
    """model_dirs: {("ja","en"): Path, ("en","ja"): Path}。各フォルダーに CTranslate2 モデルと
    source.spm / target.spm を置く。初回使用時に読み込む。"""

    def __init__(self, model_dirs: Dict[Tuple[str, str], Path], threads: int = 0):
        self.model_dirs = model_dirs
        self.threads = threads
        self._loaded: Dict[Tuple[str, str], tuple] = {}
        self._lock = threading.Lock()

    def _get(self, pair):
        if pair not in self._loaded:
            import ctranslate2
            import sentencepiece as spm

            d = Path(self.model_dirs[pair])
            if not (d / "model.bin").exists():
                raise FileNotFoundError(f"翻訳モデルがありません: {d}")
            tr = ctranslate2.Translator(
                str(d), device="cpu", compute_type="int8", inter_threads=1, intra_threads=self.threads
            )
            sp_src = spm.SentencePieceProcessor(model_file=str(d / "source.spm"))
            sp_tgt = spm.SentencePieceProcessor(model_file=str(d / "target.spm"))
            self._loaded[pair] = (tr, sp_src, sp_tgt)
        return self._loaded[pair]

    def translate(self, text: str, src: str, tgt: str) -> str:
        sentences = split_sentences(text, src)
        if not sentences:
            return ""
        with self._lock:
            tr, sp_src, sp_tgt = self._get((src, tgt))
            batch = [sp_src.encode(s, out_type=str) + ["</s>"] for s in sentences]
            results = tr.translate_batch(batch, beam_size=4, max_decoding_length=256)
        outs = [sp_tgt.decode(r.hypotheses[0]).strip() for r in results]
        return ("" if tgt == "ja" else " ").join(outs)
