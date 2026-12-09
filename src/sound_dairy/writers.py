"""文字起こし結果をさまざまな形式で書き出す。"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Callable, Dict, List


@dataclass
class Segment:
    start: float
    end: float
    text: str


def _timestamp(seconds: float, sep: str) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def to_txt(segments: List[Segment], meta: dict) -> str:
    return "\n".join(s.text.strip() for s in segments) + "\n"


def to_srt(segments: List[Segment], meta: dict) -> str:
    blocks = []
    for i, s in enumerate(segments, 1):
        blocks.append(
            f"{i}\n{_timestamp(s.start, ',')} --> {_timestamp(s.end, ',')}\n{s.text.strip()}\n"
        )
    return "\n".join(blocks)


def to_vtt(segments: List[Segment], meta: dict) -> str:
    lines = ["WEBVTT", ""]
    for s in segments:
        lines.append(f"{_timestamp(s.start, '.')} --> {_timestamp(s.end, '.')}")
        lines.append(s.text.strip())
        lines.append("")
    return "\n".join(lines)


def to_json(segments: List[Segment], meta: dict) -> str:
    data = dict(meta)
    data["text"] = "".join(s.text for s in segments).strip()
    data["segments"] = [asdict(s) for s in segments]
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


WRITERS: Dict[str, Callable[[List[Segment], dict], str]] = {
    "txt": to_txt,
    "srt": to_srt,
    "vtt": to_vtt,
    "json": to_json,
}
