"""認識結果の後処理。

- 聞き間違いの定番の除去: Whisper は無音や雑音の区間で、話されていない決まり文句
  （「ご視聴ありがとうございました」など）を作り出すことがある。発話全体がその文句だけのときに捨てる。
- 置換リスト: 人名・製品名などの誤変換を、保存・翻訳の前に決まった表記へ直す。
- 用語集: よく使う人名・製品名・専門用語を、音声認識のヒント（初期プロンプト）として渡す。
"""

from __future__ import annotations

import re
import threading
import unicodedata
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

# 発話全体がこれだけなら捨てる。会議で実際に言いうるもの（「ご清聴ありがとうございました」など）は入れない。
DEFAULT_HALLUCINATIONS: Tuple[str, ...] = (
    "ご視聴ありがとうございました",
    "ご視聴ありがとうございます",
    "ご視聴いただきありがとうございました",
    "最後までご視聴いただきありがとうございました",
    "最後までご視聴ありがとうございました",
    "チャンネル登録よろしくお願いします",
    "チャンネル登録お願いします",
    "チャンネル登録をお願いいたします",
    "高評価とチャンネル登録お願いします",
    "字幕視聴ありがとうございました",
    "thank you for watching",
    "thanks for watching",
    "please subscribe",
    "please subscribe to my channel",
    "subtitles by the amara.org community",
)

# 比べるときに無視する記号（句読点・空白・括弧・音符など）
_IGNORE = re.compile(r"[\s\u3000。、．，,.!！?？・…‥「」『』（）()\[\]【】〈〉《》\"'“”‘’♪〜~-]+")

#: 用語集を初期プロンプトにするときの上限（Whisper のプロンプトは約 224 トークンまで）
GLOSSARY_MAX_CHARS = 200


def normalize(text: str) -> str:
    return _IGNORE.sub("", unicodedata.normalize("NFKC", text)).casefold()


class HallucinationFilter:
    def __init__(self, phrases: Sequence[str] = DEFAULT_HALLUCINATIONS):
        keys = {normalize(p) for p in phrases}
        # 長い文句から先に取り除く（短い文句が長い文句の一部を先に消さないように）
        self._keys = sorted((k for k in keys if k), key=len, reverse=True)

    def is_hallucination(self, text: str) -> bool:
        """発話全体が定番の文句（とその繰り返し）だけなら True。文の一部に含まれるだけなら残す。"""
        rest = normalize(text)
        if not rest or not self._keys:
            return False
        for k in self._keys:
            rest = rest.replace(k, "")
        return rest == ""


@dataclass
class Rule:
    pattern: re.Pattern
    replacement: str


def parse_replacements(lines: Sequence[str]) -> List[Rule]:
    """「認識された語 => 正しい表記」の並び。「re:正規表現 => 表記」で正規表現も使える。
    空行と # で始まる行は無視する。書き方の誤りは ValueError（何行目かを示す）。"""
    rules: List[Rule] = []
    for n, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        src, sep, dst = line.partition("=>")
        src, dst = src.strip(), dst.strip()
        if not sep or not src:
            raise ValueError(f"置換リストの {n} 行目は「認識された語 => 正しい表記」の形で書いてください: {line}")
        if src.startswith("re:"):
            try:
                pat = re.compile(src[3:].strip())
            except re.error as e:
                raise ValueError(f"置換リストの {n} 行目の正規表現が正しくありません（{e}）: {line}") from e
            if pat.pattern == "":
                raise ValueError(f"置換リストの {n} 行目の正規表現が空です: {line}")
            rules.append(Rule(pat, dst))
        else:
            rules.append(Rule(re.compile(re.escape(src)), dst.replace("\\", "\\\\")))
    return rules


def glossary_prompt(terms: Sequence[str]) -> Optional[str]:
    """用語集から音声認識用のヒントを作る。指示文ではなく、用語を並べた文脈として渡す。"""
    words: List[str] = []
    total = 0
    for t in terms:
        t = t.strip()
        if not t or t.startswith("#") or t in words:
            continue
        if total + len(t) + 1 > GLOSSARY_MAX_CHARS:
            break
        words.append(t)
        total += len(t) + 1
    return "、".join(words) + "。" if words else None


@dataclass
class TextRules:
    """設定から作る後処理一式。設定の変更はすぐに次の発話から反映する（実行中の記録も含む）。"""

    filter_enabled: bool = True
    hallucination: HallucinationFilter = field(default_factory=HallucinationFilter)
    replacements: List[Rule] = field(default_factory=list)
    prompt: Optional[str] = None
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @classmethod
    def from_settings(cls, s) -> "TextRules":
        r = cls()
        r.update(s)
        return r

    def update(self, s) -> None:
        filt = HallucinationFilter(tuple(DEFAULT_HALLUCINATIONS) + tuple(s.hallucination_extra or ()))
        reps = parse_replacements(s.replacements or ())
        prompt = glossary_prompt(s.glossary or ())
        with self._lock:
            self.filter_enabled = bool(s.hallucination_filter)
            self.hallucination, self.replacements, self.prompt = filt, reps, prompt

    def drop(self, text: str) -> bool:
        with self._lock:
            return self.filter_enabled and self.hallucination.is_hallucination(text)

    def apply(self, text: str) -> str:
        with self._lock:
            rules = self.replacements
        for r in rules:
            text = r.pattern.sub(r.replacement, text)
        return text

    def asr_prompt(self, previous: Optional[str]) -> Optional[str]:
        """用語集のヒントと、途中確定した直前の発話（文脈）をつなげる。"""
        with self._lock:
            glossary = self.prompt
        parts = [p for p in (glossary, previous) if p]
        return " ".join(parts) if parts else None
