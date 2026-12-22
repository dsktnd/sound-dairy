"""録音済みファイルの確認と、16 kHz モノラルへの逐次デコード（UI-02）。

初版の対象は WAV（PCM）、MP3、M4A（AAC）、FLAC。拡張子と実際の中身の両方を確認する。
ファイル全体をメモリに載せず、少しずつ読み出す。元ファイルは読み取り専用で開く。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

import numpy as np

from .settings import SAMPLE_RATE

# 拡張子 → (コンテナ名に含まれるべき語, 許可するコーデック名の接頭辞)
SUPPORTED = {
    ".wav": ("wav", ("pcm_",)),
    ".mp3": ("mp3", ("mp3",)),
    ".m4a": ("mp4", ("aac",)),
    ".flac": ("flac", ("flac",)),
}


class UnsupportedAudio(Exception):
    """対応外・破損などで読み込めないファイル。メッセージは利用者向けの理由。"""


@dataclass
class AudioInfo:
    path: Path
    duration: float
    container: str
    codec: str
    sample_rate: int
    channels: int


def probe(path: Path) -> AudioInfo:
    import av

    path = Path(path)
    ext = path.suffix.lower()
    if ext not in SUPPORTED:
        raise UnsupportedAudio(
            f"対応していない形式です（{ext or '拡張子なし'}）。WAV、MP3、M4A、FLAC を選んでください。"
        )
    if not path.is_file():
        raise UnsupportedAudio("ファイルが見つかりません。")
    want_container, want_codecs = SUPPORTED[ext]
    try:
        with av.open(str(path), mode="r") as c:
            streams = c.streams.audio
            if not streams:
                raise UnsupportedAudio("音声トラックがありません。")
            st = streams[0]
            codec = st.codec_context.name
            container = c.format.name
            duration = None
            if st.duration is not None and st.time_base is not None:
                duration = float(st.duration * st.time_base)
            elif c.duration is not None:
                duration = c.duration / 1_000_000
            if duration is None:  # 長さが記録されていない場合は数える
                duration = sum(f.samples for f in c.decode(st)) / st.codec_context.sample_rate
            info = AudioInfo(
                path=path,
                duration=float(duration),
                container=container,
                codec=codec,
                sample_rate=st.codec_context.sample_rate,
                channels=st.codec_context.channels,
            )
    except UnsupportedAudio:
        raise
    except Exception as e:  # noqa: BLE001
        raise UnsupportedAudio(f"ファイルを読み込めません（破損または形式不一致）: {e}") from e
    if want_container not in info.container.split(","):
        raise UnsupportedAudio(
            f"拡張子は {ext} ですが、中身は {info.container} 形式です。正しい拡張子のファイルを選んでください。"
        )
    if not info.codec.startswith(want_codecs):
        raise UnsupportedAudio(f"{ext} 内の音声形式（{info.codec}）には対応していません。")
    return info


def iter_pcm(path: Path, block_sec: float = 1.0, start: float = 0.0) -> Iterator[np.ndarray]:
    """16 kHz・モノラル・float32 の音声を block_sec ごとに返す。start 秒より前は読み飛ばす（続きから処理）。"""
    skip = int(round(max(0.0, start) * SAMPLE_RATE))
    for block in _iter_pcm(path, block_sec):
        if skip >= len(block):
            skip -= len(block)
            continue
        if skip:
            block, skip = block[skip:], 0
        yield block


def _iter_pcm(path: Path, block_sec: float = 1.0) -> Iterator[np.ndarray]:
    import av

    block = int(block_sec * SAMPLE_RATE)
    buf: list = []
    buffered = 0
    resampler = av.AudioResampler(format="flt", layout="mono", rate=SAMPLE_RATE)
    try:
        with av.open(str(path), mode="r") as c:
            st = c.streams.audio[0]
            for frame in c.decode(st):
                frame.pts = None
                for out in resampler.resample(frame):
                    arr = out.to_ndarray().reshape(-1)
                    buf.append(arr)
                    buffered += len(arr)
                    while buffered >= block:
                        data = np.concatenate(buf)
                        yield data[:block]
                        rest = data[block:]
                        buf, buffered = [rest], len(rest)
            for out in resampler.resample(None):
                buf.append(out.to_ndarray().reshape(-1))
    except av.error.InvalidDataError as e:  # 途中から壊れている
        raise UnsupportedAudio(f"ファイルの途中が破損しています: {e}") from e
    if buf:
        data = np.concatenate(buf)
        for i in range(0, len(data), block):
            yield data[i : i + block]
