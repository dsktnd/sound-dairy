"""登録した自分の声と、録音の中の話者を照らし合わせる。

声の特徴（話者分離のモデルが出すベクトル）は PC の中の履歴（SQLite）にだけ保存する。
他人の発言に自分の名前が付くほうが困るため、確信が持てないときは誰も選ばない。
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

# 手元の録音（10 人。残響・雑音・帯域を変えたもの）では、別の人は最大 0.64、
# 同じ人の別条件は 3 秒以上話していれば 88 % が 0.65 以上だった
MATCH = 0.65
MARGIN = 0.05  # 2 番目に近い話者との差がこれより小さければ選ばない
MIN_SECONDS = 5.0  # これより短い声は、登録にも照合にも使わない
UNLIKE = 0.4  # 登録済みの声とこれより離れていれば、別の人の声ではないか確かめてもらう
MAX_SAMPLES = 10  # 登録できる声の数（超えたら古いものから消す）


def similarity(voice: np.ndarray, samples: Sequence[np.ndarray]) -> Optional[float]:
    """登録した声のうち、いちばん近いものとの近さ（-1～1）。比べられるものがなければ None。"""
    scores = [float(np.dot(voice, s)) for s in samples if len(s) == len(voice)]
    return max(scores) if scores else None


def find_me(voices: Dict[int, Tuple[float, np.ndarray]], samples: List[np.ndarray]) -> Optional[Tuple[int, float]]:
    """voices（話者: (話した秒数, 声の特徴)）の中の自分を (話者, 近さ) で返す。確信が持てなければ None。"""
    scores = {k: similarity(v, samples) for k, (_, v) in voices.items()}
    ranked = sorted(((s, k) for k, s in scores.items() if s is not None), reverse=True)
    if not ranked:
        return None
    best, who = ranked[0]
    if best < MATCH or voices[who][0] < MIN_SECONDS:
        return None
    if len(ranked) > 1 and best - ranked[1][0] < MARGIN:
        return None
    return who, best
