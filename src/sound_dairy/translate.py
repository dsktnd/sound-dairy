"""日英翻訳（OPUS-MT と M2M-100 を CTranslate2 で実行）。"""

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


class LocalTranslator:
    """model_dirs: {("ja","en"): Path, ("en","ja"): Path}。各フォルダーに CTranslate2 モデルと
    OPUS-MT 用の source.spm / target.spm または M2M-100 の共通辞書を置く。"""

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
            multilingual = (d / "sentencepiece.bpe.model").is_file()
            if multilingual:
                sp_src = sp_tgt = spm.SentencePieceProcessor(model_file=str(d / "sentencepiece.bpe.model"))
            else:
                sp_src = spm.SentencePieceProcessor(model_file=str(d / "source.spm"))
                sp_tgt = spm.SentencePieceProcessor(model_file=str(d / "target.spm"))
            self._loaded[pair] = (tr, sp_src, sp_tgt, multilingual)
        return self._loaded[pair]

    def translate(self, text: str, src: str, tgt: str) -> str:
        sentences = split_sentences(text, src)
        if not sentences:
            return ""
        with self._lock:
            tr, sp_src, sp_tgt, multilingual = self._get((src, tgt))
            batch = [sp_src.encode(s, out_type=str) + ["</s>"] for s in sentences]
            if multilingual:
                batch = [[f"__{src}__", *tokens] for tokens in batch]
                results = tr.translate_batch(batch, target_prefix=[[f"__{tgt}__"] for _ in batch],
                                             beam_size=3, max_decoding_length=256)
            else:
                results = tr.translate_batch(batch, beam_size=4, max_decoding_length=256)
        # M2M-100 の先頭は指定した出力言語トークン。
        start = 1 if multilingual else 0
        outs = [sp_tgt.decode(r.hypotheses[0][start:]).strip() for r in results]
        return ("" if tgt == "ja" else " ").join(outs)


# 既存の呼び出し元との互換性
OpusMtTranslator = LocalTranslator
